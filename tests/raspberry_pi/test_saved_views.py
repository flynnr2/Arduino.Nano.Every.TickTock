"""The retired saved-view workers cannot be started by a dashboard request."""
import pytest

from pendulum_pi.config import Settings
from pendulum_pi import views
from pendulum_pi.__main__ import main


def test_environment_fit_is_offline_and_creates_no_queue(tmp_path):
    settings = Settings(data_dir=tmp_path/'golden', runtime_dir=tmp_path/'runtime')
    result = views.request_environment(settings, 100., 1000.)
    assert result['state'] == 'unavailable' and result['segments'] == []
    assert 'offline' in result['message']
    assert not settings.data_dir.exists() and not settings.runtime_dir.exists()
    assert not hasattr(views, 'run_views')
    with pytest.raises(ValueError):
        views.request_environment(settings, float('nan'), 1000.)


def test_views_service_command_is_retired():
    with pytest.raises(SystemExit) as error:
        main(['views', '--config', 'unused.json'])
    assert error.value.code == 2
