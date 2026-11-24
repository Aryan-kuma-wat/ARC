"""
ARC Observer Component - Milestone 1B
Gathers current OS system state telemetry without evaluation.
"""

import os
import time
import subprocess
from typing import Dict, Any, Optional
from models import ExpectedState


class Observer:
    """Gathers actual OS system state observations into raw telemetry objects"""

    def __init__(self, timeout_seconds: float = 2.0, poll_interval: float = 0.15):
        self.timeout_seconds = timeout_seconds
        self.poll_interval = poll_interval

    def _check_process_running_once(self, process_name: str) -> Optional[bool]:
        """Execute tasklist once to check if process_name is running"""
        if not process_name:
            return None
        
        try:
            proc_clean = process_name.lower().strip()
            if not proc_clean.endswith('.exe') and not 'shell:' in proc_clean:
                proc_clean += '.exe'
            
            result = subprocess.run(
                ['tasklist', '/FI', f'IMAGENAME eq {proc_clean}'],
                capture_output=True,
                text=True,
                timeout=2,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
            )
            if result.returncode == 0:
                return proc_clean.lower() in result.stdout.lower()
            return None
        except Exception:
            return None

    def is_process_running(
        self,
        process_name: Optional[str],
        timeout_seconds: Optional[float] = None,
        poll_interval: Optional[float] = None,
        expect_running: bool = True
    ) -> Optional[bool]:
        """
        Check if a process is running using bounded settlement polling.

        Args:
            process_name: Process name (e.g. "chrome.exe")
            timeout_seconds: Maximum time to poll in seconds (defaults to self.timeout_seconds)
            poll_interval: Polling sleep interval in seconds (defaults to self.poll_interval)
            expect_running: Target state. If True, exits immediately when process is found.
                            If False, exits immediately when process is not found.
        """
        if not process_name:
            return None

        timeout = self.timeout_seconds if timeout_seconds is None else timeout_seconds
        interval = self.poll_interval if poll_interval is None else poll_interval

        # Check once immediately
        running = self._check_process_running_once(process_name)
        if running is None:
            return None  # Telemetry query failed

        if expect_running and running is True:
            return True
        if not expect_running and running is False:
            return False

        if timeout <= 0:
            return running

        # Bounded polling loop
        start_time = time.time()
        while (time.time() - start_time) < timeout:
            time.sleep(interval)
            running = self._check_process_running_once(process_name)
            if running is None:
                return None
            if expect_running and running is True:
                return True
            if not expect_running and running is False:
                return False

        return running

    def file_exists(self, path: Optional[str]) -> Optional[bool]:
        """
        Check if a file or directory exists on disk.
        Returns True if exists, False if not, None if check fails.
        """
        if not path:
            return None
        try:
            return os.path.exists(path)
        except Exception:
            return None

    def observe_state(self, expected_state: Optional[ExpectedState]) -> Dict[str, Any]:
        """
        Gather raw OS observation telemetry for an ExpectedState invariant.
        
        Returns:
            Dict containing telemetry details:
            {
                'telemetry_available': bool,
                'process_checked': str or None,
                'process_running': bool or None,
                'file_checked': str or None,
                'file_exists': bool or None,
                'timestamp': float
            }
        """
        if not expected_state:
            return {
                'telemetry_available': False,
                'process_checked': None,
                'process_running': None,
                'file_checked': None,
                'file_exists': None,
                'timestamp': time.time()
            }

        proc_checked = expected_state.process_name
        expect_running = expected_state.expect_process_running
        proc_running = (
            self.is_process_running(proc_checked, expect_running=expect_running)
            if proc_checked
            else None
        )
        
        file_checked = expected_state.file_path
        file_exists = self.file_exists(file_checked) if file_checked else None
        
        # Telemetry is available if at least one requested invariant query succeeded
        telemetry_available = True
        if proc_checked and proc_running is None:
            telemetry_available = False
        if file_checked and file_exists is None:
            telemetry_available = False

        return {
            'telemetry_available': telemetry_available,
            'process_checked': proc_checked,
            'process_running': proc_running,
            'file_checked': file_checked,
            'file_exists': file_exists,
            'url_domain': expected_state.url_domain,
            'timed_out': (proc_checked is not None and expect_running is True and proc_running is False),
            'timestamp': time.time()
        }
