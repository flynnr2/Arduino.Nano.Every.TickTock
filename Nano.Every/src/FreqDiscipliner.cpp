#include "FreqDiscipliner.h"

namespace {
static constexpr uint8_t kMadWindowSize = 31;

// Q16 retains sub-tick EWMA corrections for every supported shift (1..15).
// Shifting the unsigned magnitude truncates toward zero on both sides; signed
// right shift would introduce a negative-error bias. The update is a convex
// combination in [0, UINT32_MAX << 16], so intermediates fit in int64_t.
static uint32_t update_frequency(uint64_t& state_q16, uint32_t sample, uint8_t shift) {
  const int64_t target = (int64_t)((uint64_t)sample << 16);
  const int64_t error = target - (int64_t)state_q16;
  const uint64_t step = (uint64_t)(error < 0 ? -error : error) >> shift;
  state_q16 = (error < 0) ? state_q16 - step : state_q16 + step;
  return (uint32_t)((state_q16 + 32768ULL) >> 16);
}

static uint32_t abs_i32(int32_t v) {
  return (uint32_t)(v >= 0 ? v : -v);
}

static uint32_t median_u32(uint32_t *vals, uint8_t n) {
  for (uint8_t i = 1; i < n; i++) {
    uint32_t v = vals[i];
    uint8_t j = i;
    while (j > 0 && vals[j - 1] > v) {
      vals[j] = vals[j - 1];
      j--;
    }
    vals[j] = v;
  }
  return vals[n / 2];
}

static uint32_t mad_from_residuals(const int32_t* residuals, uint8_t n) {
  if (n == 0U) return 0U;

  uint32_t mags[kMadWindowSize];
  for (uint8_t i = 0; i < n; ++i) {
    mags[i] = abs_i32(residuals[i]);
  }
  const uint32_t med_abs = median_u32(mags, n);
  for (uint8_t i = 0; i < n; ++i) {
    const uint32_t a = abs_i32(residuals[i]);
    mags[i] = (a > med_abs) ? (a - med_abs) : (med_abs - a);
  }
  return median_u32(mags, n);
}

} // namespace

void FreqDiscipliner::reset(uint32_t f_cpu_nominal) {
  state_ = DiscState::FREE_RUN;
  f_fast_ = f_cpu_nominal;
  f_slow_ = f_cpu_nominal;
  f_hat_ = f_cpu_nominal;
  fast_q16_ = (uint64_t)f_cpu_nominal << 16;
  slow_q16_ = (uint64_t)f_cpu_nominal << 16;
  r_ppm_ = 0;
  mad_legacy_ticks_ = 0;
  res_head_ = 0;
  res_fill_ = 0;
  lock_streak_ = 0;
  unlock_streak_ = 0;
  transition_streak_ = 0;
  acq_start_ms_ = 0;
  holdover_start_ms_ = 0;
  holdover_age_ms_ = 0;
  last_good_slow_ = f_cpu_nominal;
}

void FreqDiscipliner::observe(PpsValidator::SampleClass cls, bool pps_valid, uint32_t n_k, uint32_t now_ms, bool had_recent_anomaly, bool resume_reference_hold) {
  if (state_ == DiscState::HOLDOVER) holdover_age_ms_ = now_ms - holdover_start_ms_;
  else holdover_age_ms_ = 0;
  transition_streak_ = 0;

  if (pps_valid && state_ == DiscState::FREE_RUN) {
    state_ = DiscState::ACQUIRE;
    acq_start_ms_ = now_ms;
    lock_streak_ = 0;
    unlock_streak_ = 0;
  } else if (!pps_valid && state_ == DiscState::DISCIPLINED) {
    state_ = DiscState::HOLDOVER;
    holdover_start_ms_ = now_ms;
    last_good_slow_ = f_slow_;
    f_hat_ = last_good_slow_;
  } else if (!pps_valid && state_ == DiscState::ACQUIRE) {
    state_ = DiscState::FREE_RUN;
    unlock_streak_ = 0;
  } else if (pps_valid && state_ == DiscState::HOLDOVER) {
    if (resume_reference_hold && cls == PpsValidator::SampleClass::OK && !had_recent_anomaly &&
        holdover_age_ms_ <= Tunables::ppsHoldoverMsActive()) {
      state_ = DiscState::DISCIPLINED;
      holdover_age_ms_ = 0;
    } else {
      state_ = DiscState::ACQUIRE;
      acq_start_ms_ = now_ms;
      lock_streak_ = 0;
    }
    unlock_streak_ = 0;
  }

  const bool sample_ok = (cls == PpsValidator::SampleClass::OK);
  if (pps_valid && sample_ok) {
    f_fast_ = update_frequency(fast_q16_, n_k, Tunables::ppsFastShiftActive());
    f_slow_ = update_frequency(slow_q16_, n_k, Tunables::ppsSlowShiftActive());

    const uint32_t abs_diff = (f_fast_ > f_slow_) ? (f_fast_ - f_slow_) : (f_slow_ - f_fast_);
    r_ppm_ = (f_slow_ > 0) ? (uint32_t)((1000000ULL * abs_diff) / f_slow_) : 0;

    const uint16_t lo = Tunables::ppsBlendLoPpmActive();
    const uint16_t hi = Tunables::ppsBlendHiPpmActive();
    uint16_t w_q16 = 0;
    if (r_ppm_ <= lo) w_q16 = 0;
    else if (r_ppm_ >= hi) w_q16 = 65535;
    else {
      // lo < r_ppm_ < hi <= UINT16_MAX, so (r_ppm_ - lo) * 65535 fits in 32 bits.
      w_q16 = ((r_ppm_ - lo) * 65535U) / (hi - lo);
    }

    f_hat_ = (uint32_t)(((uint64_t)f_slow_ * (65535U - w_q16) + (uint64_t)f_fast_ * w_q16) / 65535U);

    // The state machine uses one residual per sample. ACQUIRE/FREE_RUN use the
    // blended estimate, and DISCIPLINED/HOLDOVER use the slow estimate.
    const bool use_slow_legacy_residual =
        (state_ == DiscState::DISCIPLINED) || (state_ == DiscState::HOLDOVER);
    const uint32_t legacy_estimate = use_slow_legacy_residual ? f_slow_ : f_hat_;
    legacy_residuals_[res_head_] = (int32_t)n_k - (int32_t)legacy_estimate;
    if (++res_head_ == W_MAD) res_head_ = 0;
    if (res_fill_ < W_MAD) res_fill_++;
    mad_legacy_ticks_ = mad_from_residuals(legacy_residuals_, res_fill_);

    const bool lock_ok = (r_ppm_ < lockFrequencyErrorThresholdPpm()) &&
                         (mad_legacy_ticks_ < lockMadThresholdTicks()) &&
                         !had_recent_anomaly;
    if (lock_ok) {
      if (lock_streak_ < 255) lock_streak_++;
    } else {
      lock_streak_ = 0;
    }

    if (state_ == DiscState::ACQUIRE &&
        (uint32_t)(now_ms - acq_start_ms_) >= (uint32_t)Tunables::ppsAcquireMinMsActive() &&
        lock_streak_ >= lockConsecutiveGoodSamplesRequired()) {
      state_ = DiscState::DISCIPLINED;
      transition_streak_ = lock_streak_;
      f_hat_ = f_slow_;
      last_good_slow_ = f_slow_;
    }

    if (state_ == DiscState::DISCIPLINED) {
      f_hat_ = f_slow_;
      last_good_slow_ = f_slow_;

      const bool unlock_bad = (r_ppm_ > (uint32_t)Tunables::ppsUnlockRppmActive()) ||
                              (mad_legacy_ticks_ > (uint32_t)Tunables::ppsUnlockMadTicksActive()) ||
                              had_recent_anomaly;
      if (unlock_bad) {
        if (unlock_streak_ < 255U) unlock_streak_++;
      } else {
        unlock_streak_ = 0;
      }

      if (unlock_streak_ >= Tunables::ppsUnlockCountActive()) {
        transition_streak_ = unlock_streak_;
        state_ = DiscState::ACQUIRE;
        acq_start_ms_ = now_ms;
        lock_streak_ = 0;
        unlock_streak_ = 0;
      }
    }
  }

  if (state_ == DiscState::HOLDOVER) {
    f_hat_ = last_good_slow_;
    if ((uint32_t)(now_ms - holdover_start_ms_) > (uint32_t)Tunables::ppsHoldoverMsActive()) {
      state_ = DiscState::FREE_RUN;
    }
  }

  if (state_ == DiscState::FREE_RUN) {
    // Keep the last applied estimate until the next accepted sample.
    lock_streak_ = 0;
    unlock_streak_ = 0;
  }
}
