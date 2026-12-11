from setuptools import find_namespace_packages, setup

# Include the data-only package mapped to config/default in pyproject.toml.
setup(packages=[*find_namespace_packages('src', include=('hm', 'hm.*')), 'hm._defaults'])
