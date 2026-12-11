"""Offline verdicts over the files in a vehicle folder (scans, logs, repair log). Nothing here opens a serial port.

Ported from the old repo's tools/ with their verdict logic unchanged. Each module reads scans through
`autodiag.scan_data` and logs through `autodiag.readers`, never through `autodiag.purchase`.
"""
