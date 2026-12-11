import pytest

from fakes import BATCH, FakeVisualizer
from floorplan_service.jobs import JobRunner
from floorplan_service.settings import Settings


@pytest.fixture
def settings(tmp_path) -> Settings:
    for name in ("adapters", f"inputs/{BATCH}", "runs", "pipeline"):
        (tmp_path / name).mkdir(parents=True)
    return Settings(
        pipeline_root=tmp_path / "pipeline",
        adapter_root=tmp_path / "adapters",
        input_root=tmp_path / "inputs",
        runs_root=tmp_path / "runs",
    )


@pytest.fixture
def make_runner(settings):
    """JobRunner factory; every runner built is shut down, so no thread outlives its test.

    A test that does not care how the run was drawn gets a visualizer that
    always succeeds; one that does passes its own.
    """
    built = []

    def factory(release, visualize=None, **options) -> JobRunner:
        runner = JobRunner(release, settings.runs_root, visualize or FakeVisualizer(), **options)
        built.append(runner)
        return runner

    yield factory
    for runner in built:
        runner.shutdown()
