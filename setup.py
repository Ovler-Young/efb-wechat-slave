"""Only the build step that pyproject.toml, which holds everything else, cannot express."""
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


class BuildPyWithCatalogs(build_py):
    """Compile the .po translations, so that a build from a source checkout has them too."""

    def run(self) -> None:
        from babel.messages.mofile import write_mo
        from babel.messages.pofile import read_po
        for po in Path('efb_wechat_slave/locale').glob('*/LC_MESSAGES/*.po'):
            with po.open('rb') as src, po.with_suffix('.mo').open('wb') as dst:
                write_mo(dst, read_po(src))
        super().run()


setup(cmdclass={'build_py': BuildPyWithCatalogs})
