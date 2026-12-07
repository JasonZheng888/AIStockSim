# Vendored VeighNa event engine

`engine.py` and `__init__.py` are unmodified upstream files from
`vnpy/vnpy`, commit `fa5206fe63836f3f8cd1ebd7168fbd19a5e2ff09`.
`SOURCE.json` records exact URLs and SHA-256 digests. Only Python standard-library
modules are needed by this component; the complete vnpy application is not installed.

Retain the full `LICENSE` copyright and permission notice with source and binary
distributions containing this component. Include `LICENSE` and `SOURCE.json` in
the packaged application's third-party notices. Local integration lives in
`trading_core/events.py`, not in these upstream source files.

The upstream engine invokes handlers on its worker thread, does not isolate
handler exceptions, and does not automatically drain queued work on shutdown.
Application adapters must supply exception boundaries, Qt thread marshalling,
and an explicit flush barrier for work that needs to be saved before exit.
