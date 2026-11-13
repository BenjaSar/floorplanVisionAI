import pytest

from floorplan_service.settings import (
    DEFAULT_PIPELINE_ROOT,
    ENV_ADAPTER_ROOT,
    ENV_INPUT_ROOT,
    ENV_PIPELINE_ROOT,
    ENV_RUNS_ROOT,
    InputOutsideRoot,
    RELEASE_SCRIPT,
    Settings,
    SettingsError,
)
from fakes import BATCH

FULL_ENV = {
    ENV_ADAPTER_ROOT: "/adapters",
    ENV_INPUT_ROOT: "/inputs",
    ENV_RUNS_ROOT: "/runs",
}


def test_every_missing_variable_is_named_in_one_error():
    with pytest.raises(SettingsError) as raised:
        Settings.from_env({})
    for name in (ENV_ADAPTER_ROOT, ENV_INPUT_ROOT, ENV_RUNS_ROOT):
        assert name in str(raised.value)


def test_only_the_missing_variables_are_named():
    env = {ENV_ADAPTER_ROOT: "/adapters"}
    with pytest.raises(SettingsError) as raised:
        Settings.from_env(env)
    assert ENV_ADAPTER_ROOT not in str(raised.value)
    assert ENV_INPUT_ROOT in str(raised.value) and ENV_RUNS_ROOT in str(raised.value)


def test_an_empty_value_counts_as_missing():
    with pytest.raises(SettingsError, match=ENV_RUNS_ROOT):
        Settings.from_env({**FULL_ENV, ENV_RUNS_ROOT: ""})


def test_the_pipeline_root_defaults_to_the_submodule_and_can_be_overridden():
    assert Settings.from_env(FULL_ENV).pipeline_root == DEFAULT_PIPELINE_ROOT
    overridden = Settings.from_env({**FULL_ENV, ENV_PIPELINE_ROOT: "/elsewhere"})
    assert str(overridden.pipeline_root) == "/elsewhere"


def test_the_release_script_lives_under_the_pipeline_root(settings):
    assert settings.release_script == settings.pipeline_root / RELEASE_SCRIPT


def test_a_directory_under_the_input_root_resolves(settings):
    assert settings.resolve_input(BATCH) == (settings.input_root / BATCH).resolve()


def test_parent_traversal_is_refused(settings):
    with pytest.raises(InputOutsideRoot):
        settings.resolve_input(f"{BATCH}/../..")


def test_an_absolute_path_outside_the_root_is_refused(settings, tmp_path):
    # Path joining lets an absolute name replace the root entirely.
    with pytest.raises(InputOutsideRoot):
        settings.resolve_input(str(tmp_path))


def test_a_symlink_that_leaves_the_root_is_refused(settings, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (settings.input_root / "link").symlink_to(outside)
    with pytest.raises(InputOutsideRoot):
        settings.resolve_input("link")


@pytest.mark.parametrize("make", ["missing", "a_file"])
def test_a_name_that_is_not_a_directory_is_not_found(settings, make):
    if make == "a_file":
        (settings.input_root / make).write_text("x")
    with pytest.raises(FileNotFoundError):
        settings.resolve_input(make)


def test_refusals_never_echo_a_server_path(settings, tmp_path):
    with pytest.raises(InputOutsideRoot) as raised:
        settings.resolve_input("../..")
    assert str(tmp_path) not in str(raised.value)
