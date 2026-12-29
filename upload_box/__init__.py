"""Upload box: software for the Raspberry Pi that replaces the Windows tool.

The operator plugs in SD cards, power and network in any order; the box
copies every card to its SSD, verifies it and (package 2) uploads it to the
NAS. This package reuses the headless core of ``upload_client`` (card id,
DCIM clustering, manifest rules, mount watcher, upload engine) and never
modifies it, so the Windows tool keeps working.
"""

from __future__ import annotations
