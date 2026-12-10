#include <cassert>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <string>

#include "csv_formatter_under_test.inc"

void checkAppend(uint32_t value) {
  const std::string digits = std::to_string(value);
  for (const std::string prefix : {std::string("CSW"), std::string("CSW,0")}) {
    const std::string expected = prefix + "," + digits;
    // Include exact fit, insufficient space, and spare space; guard the buffer.
    for (size_t capacity = prefix.size() + 1; capacity <= expected.size() + 2;
         ++capacity) {
      char storage[32];
      std::memset(storage, '#', sizeof(storage));
      char* out = storage + 1;
      std::memcpy(out, prefix.c_str(), prefix.size() + 1);
      size_t pos = prefix.size();
      const bool ok = appendCommaU32(out, capacity, pos, value);
      assert(ok == (capacity > expected.size()));
      assert(pos < capacity);
      assert(storage[0] == '#');
      for (size_t i = capacity + 1; i < sizeof(storage); ++i)
        assert(storage[i] == '#');
      if (ok) {
        assert(pos == expected.size());
        assert(std::string(out) == expected);
      } else {
        assert(pos == prefix.size());
        assert(std::string(out) == prefix);
      }
    }
  }
}

int main() {
  for (uint32_t v = 0; v <= UINT16_MAX; ++v)
    checkAppend(v);
  for (uint32_t power = 10; power <= 1000000000U; power *= 10) {
    for (uint32_t v : {power - 1, power, power + 1})
      checkAppend(v);
    if (power == 1000000000U) break;
  }
  uint32_t value = 1;
  for (unsigned i = 0; i < 10000; ++i) {
    value = value * 1664525U + 1013904223U;
    checkAppend(value);
  }
  checkAppend(UINT32_MAX);
  size_t pos = 0;
  assert(!appendCommaU32(nullptr, 32, pos, UINT32_MAX));
  char out = '#';
  assert(!appendCommaU32(&out, 0, pos, 0));
  assert(out == '#' && pos == 0);
  pos = SIZE_MAX;
  assert(!appendCommaU32(&out, 1, pos, 0));
  assert(out == '#' && pos == SIZE_MAX);
}
