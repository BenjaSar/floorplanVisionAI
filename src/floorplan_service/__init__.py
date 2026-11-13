"""HTTP service around the pinned floor plan annotation release.

The pipeline lives in the `preprocessing` submodule. This package never imports
it: every run goes through `preprocessing/deploy/release.py`, so the release's
preflight and postflight checks are the only definition of "a valid run".
"""
