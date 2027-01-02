"""Include the curated, flat-module model catalog in built wheels."""

from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildPy(build_py):
    def run(self):
        super().run()
        self.copy_file("models.json", str(Path(self.build_lib) / "models.json"))

    def get_outputs(self, include_bytecode=1):
        return [
            *super().get_outputs(include_bytecode),
            str(Path(self.build_lib) / "models.json"),
        ]


setup(cmdclass={"build_py": BuildPy})
