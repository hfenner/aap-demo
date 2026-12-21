"""Infrastructure backends.

``core.infra`` selects one through ``infra/registry.py``: ``crc`` (OpenShift
Local, ``infra/crc.py``) or ``microshift`` (an existing MicroShift host,
``infra/microshift.py``). ``infra/base.py`` lists what each provides (ADR-058).
"""

from __future__ import annotations
