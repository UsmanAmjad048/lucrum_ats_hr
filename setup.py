from setuptools import setup, find_packages

with open("requirements.txt") as f:
	install_requires = f.read().strip().split("\n")

# get version from __version__ variable in lucrum_ats_hr/__init__.py
from lucrum_ats_hr import __version__ as version

setup(
	name="lucrum_ats_hr",
	version=version,
	description="Correction to",
	author="usman",
	author_email="1999usmanamjad@gmail.cpom",
	packages=find_packages(),
	zip_safe=False,
	include_package_data=True,
	install_requires=install_requires
)
