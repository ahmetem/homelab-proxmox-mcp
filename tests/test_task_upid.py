"""proxmox_get_task_log must accept the UPIDs Proxmox really produces (the user part contains '@', and '!' for API tokens) and still refuse path tricks."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest  # noqa: E402
from pydantic import ValidationError  # noqa: E402

from proxmox_mcp.tools.diag_read import TaskLogInput  # noqa: E402

REAL = [
    "UPID:pve1:00018B70:002DFED0:6B0C5CE0:qmmove:9002:root@pam:",
    "UPID:pve1:00018B70:002DFED0:6B0C5CE0:qmmove:9002:root@pam!mcp:",
    "UPID:pve1:0000A1B2:00011111:6B0C5CE0:startall::root@pam:",
]
BAD = ["UPID:x/../../etc", "UPID:a b", "UPID:a?x=1", "UPID:a#b", "../UPID:a", "UPID:" + "a" * 300, "UPID:a;b"]


@pytest.mark.parametrize("upid", REAL)
def test_real_upids_accepted(upid):
    assert TaskLogInput(upid=upid).upid == upid


@pytest.mark.parametrize("upid", BAD)
def test_path_tricks_refused(upid):
    with pytest.raises(ValidationError):
        TaskLogInput(upid=upid)
