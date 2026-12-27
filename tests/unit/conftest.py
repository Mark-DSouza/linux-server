import glob
import os
import shutil
from pathlib import Path

import pytest
from render import Renderer

ALL_TESTS = pytest.StashKey[list]()


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "template(path): the template this test checks, as <role>/<path in templates/>")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    # Before -k and -m drop any, so the coverage test sees them all.
    config.stash[ALL_TESTS] = list(items)


@pytest.fixture(scope="session")
def tested_templates(request):
    """The templates that have a test of their own."""
    return {
        mark.args[0]
        for item in request.config.stash[ALL_TESTS] if "rendered" in item.fixturenames
        for mark in item.iter_markers("template")
    }


@pytest.fixture(scope="session")
def renderer(tmp_path_factory):
    """Every template and firewall rule, rendered with the real settings."""
    return Renderer(tmp_path_factory.mktemp("render"))


@pytest.fixture
def rendered(request, renderer):
    """The rendered file of the test's `template` mark, as a path."""
    return renderer.template(request.node.get_closest_marker("template").args[0])


@pytest.fixture(scope="session")
def tool():
    """tool(name): the path of a system program that reads one of the configs.

    CI must have them all. WSL doesn't have the server programs, so there
    the tests that need one are skipped.
    """
    def tool(name):
        extra = ["/usr/sbin", *glob.glob("/usr/lib/postgresql/*/bin")]
        path = shutil.which(name, path=os.pathsep.join([os.environ["PATH"], *extra]))
        if path is None:
            (pytest.fail if os.environ.get("CI") else pytest.skip)(f"{name} is not installed")
        return Path(path)

    return tool
