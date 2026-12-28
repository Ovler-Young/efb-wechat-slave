import sys
from pathlib import Path
from setuptools import setup, find_packages
from setuptools.command.build_py import build_py

if sys.version_info < (3, 10):
    raise Exception("Python 3.10 or higher is required. Your version is %s." % sys.version)

__version__ = ""
exec(open('efb_wechat_slave/__version__.py').read())

long_description = open('README.rst').read()
tests_require = ["pytest", "mypy"]


class BuildPyWithCatalogs(build_py):
    """Compile the .po translations, so that a build from a source checkout has them too."""

    def run(self):
        from babel.messages.mofile import write_mo
        from babel.messages.pofile import read_po
        for po in Path('efb_wechat_slave/locale').glob('*/LC_MESSAGES/*.po'):
            with po.open('rb') as src, po.with_suffix('.mo').open('wb') as dst:
                write_mo(dst, read_po(src))
        super().run()


setup(
    name='efb-wechat-slave',
    packages=find_packages(exclude=["*.tests", "*.tests.*", "tests.*", "tests"]),
    version=__version__,
    description='WeChat Slave Channel for EH Forwarder Bot, based on WeChat Web API.',
    long_description=long_description,
    include_package_data=True,
    package_data={'efb_wechat_slave': ['locale/*/LC_MESSAGES/*.mo']},
    cmdclass={'build_py': BuildPyWithCatalogs},
    author='Eana Hufwe',
    author_email='ilove@1a23.com',
    url='https://ews.1a23.studio',
    license='AGPLv3+',
    python_requires='>=3.10',
    keywords=['ehforwarderbot', 'EH Forwarder Bot', 'EH Forwarder Bot Slave Channel',
              'wechat', 'weixin', 'chatbot'],
    classifiers=[
        "Development Status :: 3 - Alpha",
        "License :: OSI Approved :: GNU Affero General Public License v3 or later (AGPLv3+)",
        "Intended Audience :: Developers",
        "Intended Audience :: End Users/Desktop",
        "Programming Language :: Python :: 3 :: Only",
        "Programming Language :: Python :: 3.10",
        "Topic :: Communications :: Chat",
        "Topic :: Utilities"
    ],
    install_requires=[
        "ehforwarderbot>=2.1.0",
        "python-magic",
        "pillow",
        "pyqrcode",
        "pypng",
        "PyYaml>=5.3",
        "requests>=2.22.0",
        "urllib3>=2",
        "typing_extensions",
        "bullet",
        "cjkwrap",
        "curl_cffi>=0.17.1"
    ],
    extras_require={
        'tests': tests_require
    },
    tests_require=tests_require,
    entry_points={
        'ehforwarderbot.slave': 'blueset.wechat = efb_wechat_slave:WeChatChannel',
        'ehforwarderbot.wizard': 'blueset.wechat = efb_wechat_slave.wizard:wizard'
    }
)
