"""Build Core's OAR bridge using the ordinary distribution's dependency owner."""
from pathlib import Path
import importlib.util

from setuptools import setup
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist


ROOT = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("oar_distribution", ROOT / "loopx/hosts/oar_distribution.py")
dependencies = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dependencies)


class BuildWithOar(build_py):
    def run(self):
        if self.editable_mode:
            super().run()
            return
        with dependencies.prepared_oar_bundle(ROOT) as bundle:
            super().run()
            dependencies.copy_oar_bundle(bundle, Path(self.build_lib))


class SourceWithOar(sdist):
    def make_release_tree(self, base_dir, files):
        with dependencies.prepared_oar_bundle(ROOT) as bundle:
            super().make_release_tree(base_dir, files)
            dependencies.copy_oar_bundle(bundle, Path(base_dir))


setup(cmdclass={"build_py": BuildWithOar, "sdist": SourceWithOar})
