"""submitit must load its executors with the locked setuptools.

submitit 1.5.3 imported pkg_resources when listing executors, and
setuptools 82 removed pkg_resources: every mode=slurm_cluster sweep died
with ModuleNotFoundError after building its job configs, before submitting
a single job. Local tests never reach that import, so check it directly.
"""
from submitit.core import plugins


def test_slurm_executor_loads():
    assert "slurm" in plugins.get_executors()
