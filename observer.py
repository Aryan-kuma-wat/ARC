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

    def __init__(self):
        pass

    def is_process_running(self, process_name: Optional[str]) -> Optional[bool]:
        """
        Check if a process is running using OS tasklist.
        Returns True if running, False if not running, None if telemetry query fails.
        """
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
        proc_running = self.is_process_running(proc_checked) if proc_checked else None
        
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
            'timestamp': time.time()
        }
