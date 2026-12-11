"""Independent Windows OrdaX MCP distribution contracts (no Studio product authority)."""
import json
import re
import subprocess
import sys
import zipfile
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILDER = ROOT / "scripts/windows/build-ordax-mcp.ps1"
INNO = ROOT / "packaging/windows/ordax-mcp.iss"
WORKFLOW = ROOT / ".github/workflows/windows-mcp-candidate.yml"
INNO_COMPILER_LOCK = ROOT / "packaging/windows/inno-compiler.lock.json"


class WindowsMcpDistributionTests(unittest.TestCase):
    def test_mcp_has_independent_package_without_studio_build(self):
        builder = BUILDER.read_text(encoding="utf-8")
        installer = INNO.read_text(encoding="utf-8")
        self.assertIn("OrdaX-MCP-Setup-{#AppVersion}-x64", installer)
        self.assertIn("AppName=OrdaX MCP", installer)
        self.assertIn('AppId={{B5845369-1D88-42D2-BD77-D0F73C5DB5AE}', installer)
        self.assertNotIn("0D31F22D-8451-4CF4-9E34-F0D4D857F55F", installer)
        self.assertIn("DefaultDirName={localappdata}\\Programs\\OrdaX MCP", installer)
        self.assertIn('ordax_launcher.c', builder)
        self.assertIn("DORDAX_RUNTIME_LAUNCHER=1", builder)
        self.assertIn('Name: "{group}\\\\Conectar dispositivo"', installer)
        self.assertIn('Filename: "{app}\\\\runtime\\\\pythonw.exe"', installer)
        self.assertIn('Parameters: "-m ordax_dev_agent.owner_device_connect_gui"', installer)
        self.assertIn('Name: "{group}\\\\OrdaX MCP"', installer)
        self.assertIn(
            'Parameters: "-m ordax_dev_agent.owner_device_connect_gui --verificar-rede"',
            installer,
        )
        self.assertIn("Selecionar dispositivo para sess", installer)
        self.assertIn(
            'Parameters: "-m ordax_dev_agent.owner_device_connect_gui --selecionar-sessao"',
            installer,
        )
        self.assertIn("Canonical Owner session device selection UI missing", builder)
        self.assertIn("Private Windows GUI host missing", builder)
        self.assertIn("ordax_dev_agent.owner_device_connect_gui", builder)
        self.assertNotIn("irm ", installer)
        self.assertNotIn("npx ", installer)
        self.assertIn("ordax_dev_agent.owner_grants_cli", builder)
        self.assertIn("assert-runtime-package-capabilities.ps1", builder)
        self.assertIn("control-plane-source.lock.json", builder)
        for forbidden in ("studio-source.lock.json", "ORDAX_STUDIO_APP_SOURCE",
                          "verify-studio-presentation-handoff", "ordax-apps",
                          'DORDAX_RUNTIME_LAUNCHER=0'):
            self.assertNotIn(forbidden, builder)
        self.assertIn("studio_required = $false", builder)
        self.assertIn("signed_public_release = $false", builder)
        self.assertIn("Standalone OrdaX MCP production requires a separate signed release gate", builder)
        self.assertIn("Remove-Item $stage -Recurse -Force", builder)
        self.assertNotIn("presentation\\ORDAX Studio.exe", installer)
        self.assertNotIn("ORDAX Studio.exe\"; Flags: nowait", installer)

    def test_mcp_stage_prunes_studio_package_and_legacy_console_entrypoints(self):
        import configparser
        import tempfile

        prune = ROOT / "scripts/windows/prune-mcp-standalone-package.py"
        builder = BUILDER.read_text(encoding="utf-8")
        self.assertTrue(prune.is_file())
        self.assertIn("prune-mcp-standalone-package.py", builder)
        with tempfile.TemporaryDirectory(prefix="ordax-mcp-prune-") as temp:
            site = Path(temp)
            (site / "ordax_studio").mkdir()
            (site / "ordax_studio" / "__init__.py").write_text("", encoding="utf-8")
            bridge = site / "mcp_blender_unity"
            bridge.mkdir()
            for name in ("__init__.py", "config.py", "process.py", "server.py"):
                (bridge / name).write_text("# fixture\n", encoding="utf-8")
            cache = bridge / "__pycache__"
            cache.mkdir()
            (cache / "server.cpython-312.pyc").write_bytes(b"legacy-cache")
            bin_dir = site / "bin"
            bin_dir.mkdir()
            (bin_dir / "ordax-studio-mcp.exe").write_bytes(b"studio-mcp")
            (bin_dir / "ordax-studio.exe").write_bytes(b"studio")
            (bin_dir / "ordax-connector-mcp.exe").write_bytes(b"legacy-connector-mcp")
            (bin_dir / "forge-mcp.exe").write_bytes(b"local-forge-mcp")
            (bin_dir / "ordax-mcp.exe").write_bytes(b"legacy-remote-mcp")
            metadata = site / "ordax_runtime-0.4.8.dist-info"
            metadata.mkdir()
            (metadata / "entry_points.txt").write_text(
                "[console_scripts]\n"
                "forge-mcp = ordax_dev_agent.mcp_server:main\n"
                "ordax-mcp = ordax_dev_agent.product_mcp_server:main\n"
                "ordax-studio-mcp = ordax_studio.mcp_server:main\n"
                "ordax-project-mcp = ordax_studio.mcp_server:main\n"
                "ordax-connector-mcp = ordax_device_agent.mcp_server:main\n"
                "ordax-studio = ordax_studio.cli:main\n"
                "ordax-dev = ordax_studio.product_web_desktop:main\n",
                encoding="utf-8",
            )
            result = subprocess.run(
                [sys.executable, str(prune), str(site)],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((site / "ordax_studio").exists())
            self.assertFalse((bridge / "server.py").exists())
            self.assertFalse((cache / "server.cpython-312.pyc").exists())
            self.assertTrue((bridge / "config.py").is_file())
            self.assertTrue((bridge / "process.py").is_file())
            self.assertFalse((bin_dir / "ordax-studio-mcp.exe").exists())
            self.assertFalse((bin_dir / "ordax-studio.exe").exists())
            self.assertFalse((bin_dir / "ordax-connector-mcp.exe").exists())
            self.assertFalse((bin_dir / "ordax-mcp.exe").exists())
            self.assertTrue((bin_dir / "forge-mcp.exe").exists())
            parser = configparser.ConfigParser(interpolation=None)
            parser.read(metadata / "entry_points.txt", encoding="utf-8")
            self.assertEqual(
                dict(parser.items("console_scripts")),
                {"forge-mcp": "ordax_dev_agent.mcp_server:main"},
            )

    def test_product_mcp_and_local_runtime_do_not_import_optional_studio_modules(self):
        # The repository also ships optional Studio consumers. The independent
        # Product MCP transport and local device agent must not import them.
        # Stub only the transport SDK: the contract job intentionally tests
        # ownership/import boundaries without installing runtime dependencies.
        script = (
            "import sys, types\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "class _FakeFastMCP:\n"
            "    def __init__(self, name): self.name = name\n"
            "    def tool(self, *args, **kwargs): return lambda fn: fn\n"
            "class _FakeToolAnnotations:\n"
            "    def __init__(self, **kwargs): self.values = kwargs\n"
            "mcp_package = types.ModuleType('mcp')\n"
            "server_package = types.ModuleType('mcp.server')\n"
            "fastmcp_module = types.ModuleType('mcp.server.fastmcp')\n"
            "types_module = types.ModuleType('mcp.types')\n"
            "fastmcp_module.FastMCP = _FakeFastMCP\n"
            "types_module.ToolAnnotations = _FakeToolAnnotations\n"
            "types_module.ImageContent = type('ImageContent', (), {})\n"
            "types_module.TextContent = type('TextContent', (), {})\n"
            "httpx_module = types.ModuleType('httpx')\n"
            "class _FakeHttpxError(Exception): pass\n"
            "class _FakeConnectError(_FakeHttpxError): pass\n"
            "class _FakeConnectTimeout(_FakeConnectError): pass\n"
            "class _FakeBaseTransport: pass\n"
            "for name in ('Client', 'HTTPTransport', 'Limits', 'Timeout', 'Request', 'Response'):\n"
            "    setattr(httpx_module, name, type(name, (), {}))\n"
            "httpx_module.BaseTransport = _FakeBaseTransport\n"
            "httpx_module.HTTPError = _FakeHttpxError\n"
            "httpx_module.RequestError = _FakeHttpxError\n"
            "httpx_module.ConnectError = _FakeConnectError\n"
            "httpx_module.ConnectTimeout = _FakeConnectTimeout\n"
            "mcp_package.server = server_package\n"
            "mcp_package.types = types_module\n"
            "server_package.fastmcp = fastmcp_module\n"
            "sys.modules.update({\n"
            "    'mcp': mcp_package,\n"
            "    'mcp.server': server_package,\n"
            "    'mcp.server.fastmcp': fastmcp_module,\n"
            "    'mcp.types': types_module,\n"
            "    'httpx': httpx_module,\n"
            "})\n"
            "import ordax_dev_agent.product_mcp_server as product_mcp\n"
            "import ordax_dev_agent.main\n"
            "loaded = [name for name in sys.modules if "
            "name == 'ordax_studio' or name.startswith('ordax_studio.')]\n"
            "assert product_mcp.mcp.name == 'OrdaX MCP Remote (legacy)', product_mcp.mcp.name\n"
            "assert not loaded, loaded\n"
            "assert 'mcp_blender_unity.server' not in sys.modules\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Tool already exists:", result.stderr)

    def test_mcp_pruner_changes_trigger_candidate_validation(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        trigger = workflow.split("paths: &mcp_candidate_paths", 1)[1].split(
            "  # Only package-relevant changes", 1
        )[0]
        self.assertIn('      - "scripts/windows/prune-mcp-standalone-package.py"', trigger)

    def test_clean_windows_install_has_manual_reactivation_shortcuts_without_second_agent(self):
        installer = INNO.read_text(encoding="utf-8")
        launcher = (ROOT / "packaging/windows/ordax_launcher.c").read_text(encoding="utf-8")
        self.assertEqual(
            installer.count('Name: "{group}\\\\Iniciar ou reativar OrdaX MCP"'), 1
        )
        self.assertIn('Name: "{userdesktop}\\\\OrdaX MCP"', installer)
        self.assertIn(
            'Name: "{userdesktop}\\\\OrdaX MCP"; Filename: "{app}\\\\runtime\\\\pythonw.exe"; '
            'Parameters: "-m ordax_dev_agent.owner_device_connect_gui --verificar-rede"',
            installer,
        )
        self.assertNotIn("Verificar conex", installer)
        self.assertIn('Name: "desktopicon"', installer)
        self.assertIn("Tasks: desktopicon", installer)
        self.assertIn('Filename: "{app}\\\\{#RuntimeExe}"', installer)
        self.assertNotIn('ValueName: "OrdaX MCP"', installer)
        self.assertIn('Local\\\\ORDAXRuntime', launcher)
        self.assertIn('ERROR_ALREADY_EXISTS', launcher)
        self.assertIn('run_python_child(', launcher)
        self.assertIn('backoff_ms', launcher)
        self.assertIn('ORDAX_RUNTIME_LAUNCHER ? L"OrdaX MCP" : L"ORDAX Studio"', launcher)
        self.assertIn("O runtime privado do OrdaX MCP", launcher)
        # Task Scheduler owns lifetime across launcher crashes; no duplicate Runtime.
        self.assertIn("RunMcpLifecycle('Install'", installer)
        self.assertIn("RunMcpLifecycle('Uninstall'", installer)
        self.assertIn('ordax-mcp-lifecycle.ps1', installer)
        self.assertIn('ORDAX_RUNTIME_SUPERVISED', installer)
        self.assertIn('SetEnvironmentVariableW(L"ORDAX_RUNTIME_SUPERVISED"', launcher)
        self.assertIn("JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK", launcher)
        self.assertIn('SetEnvironmentVariableW(L"ORDAX_PERSISTENT_BREAKAWAY_ALLOWED", L"1")', launcher)
        self.assertNotIn("Register-ScheduledTask", installer)
        self.assertNotIn("ordax-agent-watchdog", installer)

    def test_upgrade_replaces_only_the_installer_owned_python_runtime(self):
        installer = INNO.read_text(encoding="utf-8")
        cleanup = 'Type: filesandordirs; Name: "{app}\\runtime"'
        self.assertEqual(installer.count("[InstallDelete]"), 1)
        self.assertEqual(installer.count(cleanup), 1)
        self.assertLess(installer.index("[InstallDelete]"), installer.index("[Files]"))
        self.assertIn("PrepareToInstall(var NeedsRestart: Boolean)", installer)
        self.assertIn("QuiesceOwnedRuntime(ExpandConstant('{app}'))", installer)
        self.assertNotIn('Type: filesandordirs; Name: "{app}"', installer)
        self.assertNotIn('Type: filesandordirs; Name: "{localappdata}', installer)

    @unittest.skipUnless(sys.platform == "win32", "Windows lifecycle guard")
    def test_upgrade_preflight_refuses_live_worker_without_killing_it(self):
        # Execute only the preflight against an isolated receipt tree; never
        # touch the real Runtime, Task Scheduler, or unrelated applications.
        script = ROOT / "scripts/windows/ordax-upgrade-quiesce.ps1"
        python_exe = Path(sys.base_prefix) / "python.exe"
        self.assertTrue(python_exe.is_file())
        with tempfile.TemporaryDirectory(prefix="ordax-upgrade-guard-") as temp:
            environment = dict(__import__("os").environ, LOCALAPPDATA=temp)
            command = [
                "powershell.exe", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-InstallRoot", str(python_exe.parent.parent),
                "-PreflightOnly",
            ]
            clear = subprocess.run(command, capture_output=True, text=True, env=environment, timeout=20)
            self.assertEqual(clear.returncode, 0, clear.stdout + clear.stderr)
            self.assertIn("ORDAX_UPGRADE_SUPERVISOR_PREFLIGHT_CLEAR", clear.stdout)
            pid_label = "feadbeef-0000-4000-8000-000000000001"
            receipt_dir = Path(temp) / "OrdaX/DevAgent/device-processes" / pid_label
            receipt_dir.mkdir(parents=True)
            manager = subprocess.Popen([str(python_exe), "-c", "import time; time.sleep(25)"])
            try:
                (receipt_dir / f"{pid_label}.json").write_text(
                    json.dumps({
                        "process_id": pid_label, "state": "running",
                        "manager_pid": manager.pid,
                        "manager_ready_at_unix": __import__("time").time(),
                    }), encoding="utf-8"
                )
                blocked = subprocess.run(command, capture_output=True, text=True, env=environment, timeout=20)
                self.assertNotEqual(blocked.returncode, 0)
                self.assertIn(
                    "ORDAX_UPGRADE_BLOCKED_SUPERVISED_PROCESS",
                    blocked.stdout + blocked.stderr,
                )
                self.assertIsNone(manager.poll(), "preflight must not terminate the worker")
            finally:
                if manager.poll() is None:
                    manager.terminate()
                manager.wait(timeout=10)

    @unittest.skipUnless(sys.platform == "win32", "Windows worker continuity assessment")
    def test_generation_assessment_never_authorizes_unproven_live_upgrade(self):
        import os
        import shutil
        import time
        from ordax_dev_agent.persistent_process_runtime import windows_child_identity, windows_pid_created_at_unix

        script = ROOT / "scripts/windows/ordax-upgrade-quiesce.ps1"
        with tempfile.TemporaryDirectory(prefix="ordax-detached-assessment-") as temp:
            base = Path(temp)
            generation = "a" * 64
            slot = base / "OrdaX/worker-generations" / generation
            slot.mkdir(parents=True)
            python = Path(sys.base_prefix) / "python.exe"
            # Use an actual interpreter image at the canonical generation path.
            shutil.copy2(python, slot / "python.exe")
            for name in ("python3.dll", f"python{sys.version_info.major}{sys.version_info.minor}.dll"):
                if (python.parent / name).exists():
                    shutil.copy2(python.parent / name, slot / name)
            env = dict(os.environ, LOCALAPPDATA=temp, PYTHONHOME=str(sys.base_prefix))
            receipt_id = "feadbeef-0000-4000-8000-000000000002"
            receipts = base / "OrdaX/DevAgent/device-processes" / receipt_id
            receipts.mkdir(parents=True)
            receipt = receipts / f"{receipt_id}.json"
            root = base / "mutable"
            root.mkdir()
            command = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                       "-File", str(script), "-InstallRoot", str(root), "-PreflightOnly", "-AssessWorkerContinuity"]
            manager = subprocess.Popen([str(slot / "python.exe"), "-c", "import time;time.sleep(100)"], env=env)
            child = None
            try:
                child = subprocess.Popen([str(python), "-c", "import time;time.sleep(100)"])
                proof = {
                    "process_id": receipt_id, "state": "running",
                    "manager_pid": manager.pid, "manager_created_at_unix": windows_pid_created_at_unix(manager.pid),
                    "child_pid": child.pid, **windows_child_identity(child),
                    "worker_generation": generation,
                    "worker_manager_cwd": str(base), "worker_child_cwd": str(base),
                    "launcher_job_name": "Local\\OrdaXRuntimeJob_123_456_1",
                    "launcher_job_breakaway_verified": True, "argv": [str(python)],
                    "manager_ready_at_unix": time.time(),
                }
                def assess(data):
                    receipt.write_text(json.dumps(data), encoding="utf-8")
                    result = subprocess.run(command, capture_output=True, text=True, errors="replace", env=env, timeout=15)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("ORDAX_UPGRADE_BLOCKED_SUPERVISED_PROCESS", result.stdout + result.stderr)
                    return result.stdout
                self.assertIn("ORDAX_UPGRADE_WORKER_CONTINUITY_ELIGIBLE", assess(proof))
                for change in ({"launcher_job_breakaway_verified": False},
                               {"manager_created_at_unix": 1},
                               {"child_created_at_unix": 1},
                               {"worker_child_cwd": str(root)}):
                    self.assertNotIn("ORDAX_UPGRADE_WORKER_CONTINUITY_ELIGIBLE", assess({**proof, **change}))
                # Verified portable mode preserves the same pair and emits a
                # receipt for the one existing journal. Default remains blocked.
                receipt.write_text(json.dumps(proof), encoding="utf-8")
                preserve = command[:-1] + ["-PreserveVerifiedWorkers"]
                result = subprocess.run(preserve, capture_output=True, text=True, errors="replace", env=env, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                snapshots = [json.loads(line.split("|", 1)[1]) for line in result.stdout.splitlines()
                             if line.startswith("ORDAX_UPGRADE_PRESERVED_WORKER|")]
                self.assertEqual(len(snapshots), 1)
                journal = base / "journal.json"
                journal.write_text(json.dumps({"schema": "ordax.mcp-dev-upgrade/4", "phase": "applying",
                                               "preservedWorkers": snapshots}), encoding="utf-8")
                root.rename(base / "previous")
                root.mkdir()
                verify = preserve + ["-ContinuityJournalPath", str(journal)]
                result = subprocess.run(verify, capture_output=True, text=True, errors="replace", env=env, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                root.rmdir()
                (base / "previous").rename(root)
                result = subprocess.run(verify, capture_output=True, text=True, errors="replace", env=env, timeout=15)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                receipt.write_text(json.dumps({**proof, "child_created_at_unix": 1}), encoding="utf-8")
                result = subprocess.run(verify, capture_output=True, text=True, errors="replace", env=env, timeout=15)
                self.assertNotEqual(result.returncode, 0)
                # The unified process scan may reject the tampered worker
                # before the preserved-receipt comparison. Both are fail-closed.
                self.assertRegex(result.stdout + result.stderr,
                                 r"ORDAX_UPGRADE_(?:PRESERVED_WORKER_CONTINUITY_LOST|BLOCKED_SUPERVISED_PROCESS)")
                self.assertNotIn("ORDAX_UPGRADE_SUPERVISOR_PREFLIGHT_CLEAR", result.stdout)
                self.assertIsNone(manager.poll())
                self.assertIsNone(child.poll())
            finally:
                for process in (manager, child):
                    if process is not None:
                        if process.poll() is None:
                            process.terminate()
                        process.wait(timeout=10)

    @unittest.skipUnless(sys.platform == "win32", "Windows launch/quiesce fence")
    def test_quiesce_exclusive_fence_preserves_parallel_starts(self):
        import os
        from ordax_dev_agent.persistent_worker_generation import shared_worker_launch_guard

        script = ROOT / "scripts/windows/ordax-upgrade-quiesce.ps1"
        with tempfile.TemporaryDirectory(prefix="ordax-launch-fence-") as directory:
            root = Path(directory)
            private = root / "OrdaX"
            private.mkdir()
            fence = private / "worker-launch.lock"
            env = dict(os.environ, LOCALAPPDATA=str(root))
            command = [
                "powershell.exe", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-File", str(script),
                "-InstallRoot", str(root / "simulated-install"),
                "-TimeoutSeconds", "1", "-PreflightOnly",
            ]
            def check():
                return subprocess.run(command, capture_output=True, text=True,
                                      errors="replace", env=env, timeout=15)
            with shared_worker_launch_guard(fence):
                with shared_worker_launch_guard(fence):
                    result = check()
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("ORDAX_UPGRADE_WORKER_LAUNCH_IN_PROGRESS",
                                  result.stdout + result.stderr)
                result = check()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ORDAX_UPGRADE_WORKER_LAUNCH_IN_PROGRESS",
                              result.stdout + result.stderr)
            result = check()
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("ORDAX_UPGRADE_SUPERVISOR_PREFLIGHT_CLEAR", result.stdout)

    @unittest.skipUnless(sys.platform == "win32", "Windows job breakaway")
    def test_canonical_supervisor_survives_disposable_launcher_job(self):
        # A private test job only. Never touch the installed Runtime, owner
        # task, process store, or any external application.
        import ctypes
        import os
        import time
        import uuid
        from ctypes import wintypes as w

        class Basic(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", w.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", w.DWORD),
                ("SchedulingClass", w.DWORD),
            ]

        class Io(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class Extended(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", Basic), ("IoInfo", Io)] + [
                (name, ctypes.c_size_t) for name in (
                    "ProcessMemoryLimit", "JobMemoryLimit",
                    "PeakProcessMemoryUsed", "PeakJobMemoryUsed",
                )
            ]

        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
        k.CreateJobObjectW.restype = w.HANDLE
        k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k.IsProcessInJob.argtypes = [w.HANDLE, w.HANDLE, ctypes.POINTER(w.BOOL)]
        k.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
        k.OpenProcess.restype = w.HANDLE
        k.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        k.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k.WaitForSingleObject.restype = w.DWORD
        k.CloseHandle.argtypes = [w.HANDLE]

        def checked(result):
            if not result:
                raise ctypes.WinError(ctypes.get_last_error())
            return result

        with tempfile.TemporaryDirectory(prefix="ordax-job-continuity-") as directory:
            base = Path(directory)
            state, log, stdin = (base / name for name in ("receipt.json", "child.log", "stdin.jsonl"))
            process_id, token = str(uuid.uuid4()), uuid.uuid4().hex
            state.write_text(json.dumps({
                "process_id": process_id, "state": "starting", "token": token,
                "started_at_unix": time.time(),
            }), encoding="utf-8")
            stdin.touch()
            worker = [
                sys.executable, "-B", "-m", "ordax_dev_agent.persistent_process_runtime",
                "--state", str(state), "--log", str(log), "--stdin-file", str(stdin),
                "--cwd", str(base), "--token", token, "--", sys.executable,
                "-u", "-c", "print('READY',flush=True); print(input(),flush=True)",
            ]
            parent_code = (
                "import json,subprocess,sys,time; input(); "
                "subprocess.Popen(json.loads(sys.argv[1]),stdin=subprocess.DEVNULL,"
                "stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,"
                "creationflags=0x01000000|0x00000200|0x00000008|0x08000000); "
                "time.sleep(60)"
            )
            job_name = f"Local\\OrdaXRuntimeJob_{os.getpid()}_{time.monotonic_ns()}_1"
            job = checked(k.CreateJobObjectW(None, job_name))
            parent = None
            manager_handle = child_handle = None
            try:
                limits = Extended()
                limits.BasicLimitInformation.LimitFlags = 0x2000 | 0x800
                checked(k.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)))
                parent = subprocess.Popen(
                    [sys.executable, "-u", "-c", parent_code, json.dumps(worker)],
                    cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, text=True,
                    env=dict(os.environ, ORDAX_RUNTIME_LAUNCHER_JOB=job_name),
                )
                checked(k.AssignProcessToJobObject(job, int(parent._handle)))
                parent.stdin.write("go\n")
                parent.stdin.flush()
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    try:
                        before = json.loads(state.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        time.sleep(0.05)
                        continue
                    if before.get("state") == "running":
                        break
                    if before.get("state") in {"failed", "exited", "stopped"}:
                        self.fail(f"worker ended before handoff: {before.get('state')}")
                    time.sleep(0.05)
                else:
                    self.fail("canonical worker handshake timed out")
                self.assertGreater(before.get("manager_created_at_unix", 0), 0)
                self.assertGreater(before.get("child_created_at_unix", 0), 0)
                self.assertTrue(Path(before["child_executable_path"]).is_absolute())
                self.assertIs(before.get("launcher_job_breakaway_verified"), True)
                self.assertEqual(before.get("launcher_job_name"), job_name)
                manager_handle = checked(k.OpenProcess(0x100000 | 0x1000, False, before["manager_pid"]))
                child_handle = checked(k.OpenProcess(0x100000 | 0x1000, False, before["child_pid"]))
                for handle in (manager_handle, child_handle):
                    inside = w.BOOL()
                    checked(k.IsProcessInJob(handle, job, ctypes.byref(inside)))
                    self.assertFalse(inside.value)
                checked(k.TerminateJobObject(job, 0))
                parent.wait(timeout=5)
                for handle in (manager_handle, child_handle):
                    self.assertEqual(k.WaitForSingleObject(handle, 0), 258)
                with stdin.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps({"text": "CONTINUITY_OK"}) + "\n")
                self.assertEqual(k.WaitForSingleObject(manager_handle, 15000), 0)
                self.assertEqual(k.WaitForSingleObject(child_handle, 5000), 0)
                after = json.loads(state.read_text(encoding="utf-8"))
                for field in ("process_id", "manager_pid", "child_pid",
                              "manager_created_at_unix", "child_created_at_unix"):
                    self.assertEqual(before[field], after[field])
                self.assertEqual(after["state"], "exited")
                self.assertEqual(after["returncode"], 0)
                self.assertIn("CONTINUITY_OK", log.read_text(encoding="utf-8"))
            finally:
                # Cooperative stop of only this test's authenticated worker.
                if manager_handle and k.WaitForSingleObject(manager_handle, 0) == 258:
                    with stdin.open("a", encoding="utf-8") as stream:
                        stream.write(json.dumps({"control": "stop"}) + "\n")
                    k.WaitForSingleObject(manager_handle, 20000)
                if parent is not None and parent.poll() is None:
                    parent.terminate()
                    parent.wait(timeout=5)
                for handle in (manager_handle, child_handle, job):
                    if handle:
                        k.CloseHandle(handle)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell native upgrade controller")
    def test_verified_candidate_quiesce_is_used_and_errors_are_classified(self):
        # Extract only the canonical function: never execute the full lifecycle,
        # Task Scheduler, or any process termination during this test.
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(encoding="utf-8")
        function = "function Invoke-QuiesceRoot {" + lifecycle.split(
            "function Invoke-QuiesceRoot {", 1
        )[1].split("function Invoke-RegisterAndLaunch {", 1)[0]
        with tempfile.TemporaryDirectory(prefix="ordax-upgrade-quiesce-contract-") as temp:
            root = Path(temp)
            installed = root / "installed"
            candidate = root / "verified-candidate"
            installed.mkdir()
            candidate.mkdir()
            old_controller = installed / "ordax-upgrade-quiesce.ps1"
            new_controller = candidate / "ordax-upgrade-quiesce.ps1"
            # An older installed script cannot satisfy new -PreflightOnly.
            old_controller.write_text("throw 'OLD_CONTROLLER_MUST_NOT_RUN'\n", encoding="utf-8")
            new_controller.write_text(
                "param([string]$InstallRoot,[int]$TimeoutSeconds,[switch]$PreflightOnly)\n"
                "if (!$PreflightOnly) { throw 'PREFLIGHT_ONLY_TEST' }\n"
                "Write-Output 'ORDAX_UPGRADE_SUPERVISOR_PREFLIGHT_CLEAR'\n",
                encoding="utf-8",
            )
            def invoke() -> subprocess.CompletedProcess[str]:
                def quote(p: Path) -> str:
                    return "'" + str(p).replace("'", "''") + "'"
                command = (
                    "$ErrorActionPreference='Stop';"
                    "$powershell=Join-Path $PSHOME 'powershell.exe';"
                    f"$updatesRoot={quote(root)};"
                    + function
                    + "try { Invoke-QuiesceRoot -Root "
                    + quote(installed)
                    + " -VerifiedControllerRoot "
                    + quote(candidate)
                    + " -PreflightOnly; exit 0 } "
                    + "catch { Write-Output $_.Exception.Message; exit 41 }"
                )
                return subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-Command", command],
                    capture_output=True, text=True, timeout=20,
                )
            passed = invoke()
            self.assertEqual(0, passed.returncode, passed.stdout + passed.stderr)
            self.assertIn("ORDAX_MCP_SUPERVISOR_PREFLIGHT_VERIFIED", passed.stdout)
            self.assertNotIn("OLD_CONTROLLER_MUST_NOT_RUN", passed.stdout + passed.stderr)

            new_controller.write_text(
                "throw 'ORDAX_UPGRADE_BLOCKED_SUPERVISED_PROCESS private/path/must/not/leak'\n",
                encoding="utf-8",
            )
            failed = invoke()
            self.assertEqual(41, failed.returncode, failed.stdout + failed.stderr)
            self.assertIn(
                "category=ORDAX_UPGRADE_BLOCKED_SUPERVISED_PROCESS",
                failed.stdout,
            )
            self.assertNotIn("private/path/must/not/leak", failed.stdout)

    @unittest.skipUnless(sys.platform == "win32", "PowerShell portable bootstrap test")
    def test_verified_external_lifecycle_bootstrap_rejects_tampering(self):
        import hashlib
        from zipfile import ZipFile

        source = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(encoding="utf-8")
        owner_utilities = (
            "function Read-OwnerJsonDocument {" + source.split(
                "function Read-OwnerJsonDocument {", 1
            )[1].split("function Assert-InstalledProduct {", 1)[0]
        )
        bootstrap_function = (
            "function Assert-VerifiedUpgradeBootstrap {" + source.split(
                "function Assert-VerifiedUpgradeBootstrap {", 1
            )[1].split("# Stage integrity is a digest", 1)[0]
        )
        commit = "a" * 40
        with tempfile.TemporaryDirectory(prefix="ordax-verified-bootstrap-") as temp:
            root = Path(temp)
            install = root / "installed"
            candidate = root / "candidate"
            install.mkdir()
            candidate.mkdir()
            manifest = {
                "schema": "ordax.mcp-windows-candidate/1",
                "product": "OrdaX MCP",
                "runtime": "ORDAX Runtime.exe",
                "runtime_source_commit": commit,
                "studio_required": False,
                "signed_public_release": False,
            }
            harness = candidate / "ordax-mcp-lifecycle.ps1"
            archive = root / f"OrdaX-MCP-Dev-{commit}.zip"
            lines = [
                "$ErrorActionPreference='Stop'",
                "Set-StrictMode -Version Latest",
                f"$installRoot='{str(install).replace(chr(39), chr(39)*2)}'",
                owner_utilities,
                bootstrap_function,
                "try {",
                f"  $verified=Assert-VerifiedUpgradeBootstrap -ArchivePath '{str(archive).replace(chr(39), chr(39)*2)}' -Commit '{commit}'",
                "  Write-Output 'ORDAX_BOOTSTRAP_MATCH'; exit 0",
                "} catch {",
                "  Write-Output $_.Exception.Message; exit 37",
                "}",
            ]
            harness.write_text("\n".join(lines) + "\n", encoding="utf-8")
            controller = candidate / "ordax-upgrade-quiesce.ps1"
            controller.write_text("param([switch]$PreflightOnly)\n", encoding="utf-8")
            (candidate / "product-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            with ZipFile(archive, "w") as writer:
                for name in ("ordax-mcp-lifecycle.ps1", "ordax-upgrade-quiesce.ps1", "product-manifest.json"):
                    writer.write(candidate / name, arcname=name)

            def run() -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    ["powershell.exe", "-NoProfile", "-NonInteractive",
                     "-ExecutionPolicy", "Bypass", "-File", str(harness)],
                    capture_output=True, text=True, timeout=20,
                )

            accepted = run()
            self.assertEqual(0, accepted.returncode, accepted.stdout + accepted.stderr)
            self.assertIn("ORDAX_BOOTSTRAP_MATCH", accepted.stdout)
            controller.write_text("throw 'tampered'\n", encoding="utf-8")
            refused = run()
            self.assertEqual(37, refused.returncode, refused.stdout + refused.stderr)
            self.assertIn("controller differs from verified archive", refused.stdout)

            controller.write_text("param([switch]$PreflightOnly)\n", encoding="utf-8")
            manifest["runtime_source_commit"] = "b" * 40
            (candidate / "product-manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )
            refused = run()
            self.assertEqual(37, refused.returncode, refused.stdout + refused.stderr)
            self.assertIn("bootstrap manifest does not match", refused.stdout)

    def test_legacy_installed_lifecycle_never_bypasses_candidate_integrity(self):
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(encoding="utf-8")
        upgrade = lifecycle.split("    'Upgrade' {", 1)[1].split("    'ReconcileUpgrade' {", 1)[0]
        self.assertIn("Assert-InstalledSource", upgrade)
        self.assertIn("Assert-InstalledProduct", upgrade)
        self.assertIn("Assert-VerifiedUpgradeBootstrap", upgrade)
        self.assertIn("Assert-DevArchive -ArchivePath $source.FullName -Commit $ExpectedCommit", upgrade)
        self.assertLess(
            upgrade.index("Assert-DevArchive -ArchivePath $source.FullName -Commit $ExpectedCommit"),
            upgrade.index("Assert-VerifiedUpgradeBootstrap"),
        )
        self.assertLess(
            upgrade.index("Assert-VerifiedUpgradeBootstrap"),
            upgrade.index("Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $bootstrapRoot -PreflightOnly"),
        )
        self.assertIn("Copy-Item -LiteralPath (Join-Path $expanded 'ordax-mcp-lifecycle.ps1')", upgrade)
        self.assertNotIn("Copy-Item -LiteralPath $lifecycle -Destination $applyScript", upgrade)

    def test_candidate_lifecycle_owns_verified_upgrade_application(self):
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(encoding="utf-8")
        self.assertIn(
            "Copy-Item -LiteralPath (Join-Path $expanded 'ordax-mcp-lifecycle.ps1')",
            lifecycle,
        )
        self.assertNotIn(
            "Copy-Item -LiteralPath $lifecycle -Destination $applyScript",
            lifecycle,
        )
        # The verified controller may only be used after prepared-tree digest validation.
        self.assertIn(
            "Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $expanded -PreflightOnly",
            lifecycle,
        )
        self.assertIn(
            "Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $expanded -PreserveVerifiedWorkers -ContinuityJournalPath $journalPath\n",
            lifecycle,
        )

    def test_local_candidate_requires_clean_sources_and_supports_user_inno(self):
        builder = BUILDER.read_text(encoding="utf-8")
        self.assertIn(
            "git -C $root status --porcelain --untracked-files=all -- . ':(exclude).ordax/platform'", builder,
        )
        self.assertIn(
            'if ($LASTEXITCODE -ne 0 -or $dirty.Count -ne 0)', builder,
        )
        self.assertIn("Runtime source must be clean for candidate packaging", builder)
        self.assertIn('Join-Path $root "pyproject.toml"', builder)
        self.assertNotIn("open('pyproject.toml','rb')", builder)
        self.assertIn('Programs\\Inno Setup 6\\ISCC.exe', builder)
        self.assertIn('Test-Path -LiteralPath $_ -PathType Leaf', builder)
        self.assertIn('MSVC and Windows SDK developer environment required', builder)
        self.assertLess(builder.index('foreach ($nativeTool'), builder.index('Remove-Item $stage'))
        self.assertNotIn(
            '$env:GITHUB_ACTIONS -eq "true" -and $dirty.Count', builder,
        )

    def test_locked_nested_platform_checkout_is_only_source_status_exclusion(self):
        # Reproduce the CI layout without downloading or rebuilding the Platform.
        # Every other untracked file and every tracked mutation must still fail.
        with tempfile.TemporaryDirectory(prefix="ordax-mcp-git-") as temporary:
            repo = Path(temporary) / "runtime"
            repo.mkdir()
            subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
            tracked = repo / "tracked.py"
            tracked.write_text("original\n", encoding="utf-8")
            subprocess.run(["git", "add", "tracked.py"], cwd=repo, check=True)
            subprocess.run(
                ["git", "-c", "user.name=OrdaX Test",
                 "-c", "user.email=test@ordax.invalid", "commit", "-qm", "init"],
                cwd=repo, check=True,
            )
            platform = repo / ".ordax" / "platform"
            platform.mkdir(parents=True)
            subprocess.run(["git", "init", "-q"], cwd=platform, check=True)
            (platform / "reference.txt").write_text("pinned checkout\n", encoding="utf-8")

            command = [
                "git", "status", "--porcelain", "--untracked-files=all",
                "--", ".", ":(exclude).ordax/platform",
            ]

            def dirty() -> str:
                return subprocess.check_output(command, cwd=repo, text=True)

            self.assertEqual(dirty(), "", "only the pinned checkout is excluded")
            extra = repo / "unexpected-source.py"
            extra.write_text("must block\n", encoding="utf-8")
            self.assertIn("unexpected-source.py", dirty())
            extra.unlink()
            tracked.write_text("modified\n", encoding="utf-8")
            self.assertIn("tracked.py", dirty())

    def test_no_duplicate_agent_or_clobber_of_existing_studio_installation(self):
        builder = BUILDER.read_text(encoding="utf-8")
        installer = INNO.read_text(encoding="utf-8")
        self.assertIn("InitializeSetup()", installer)
        self.assertIn("Programs\\ORDAX\\ORDAX Runtime.exe", installer)
        self.assertIn("Programs\\ORDAX\\ORDAX Studio.exe", installer)
        self.assertIn("ordax-upgrade-quiesce.ps1", installer)
        self.assertIn("PrepareToInstall(var NeedsRestart: Boolean)", installer)
        self.assertIn("InitializeUninstall()", installer)
        # Inno MsgBox is not silenced by /SUPPRESSMSGBOXES. An error must
        # block uninstall without hanging a headless runner or customer host.
        self.assertIn("SuppressibleMsgBox(", installer)
        self.assertNotIn("    MsgBox(", installer)
        self.assertIn("ORDAX_MCP_QUIESCE_FAILED", installer)
        self.assertNotIn('ValueName: "OrdaX MCP"', installer)
        self.assertNotIn('ValueName: "ORDAX Runtime"', installer)
        self.assertIn('ordax-mcp-lifecycle.ps1', builder)
        self.assertIn('ordax-agent-watchdog.ps1', builder)
        lifecycle = (ROOT / 'scripts/windows/ordax-mcp-lifecycle.ps1').read_text(encoding='utf-8')
        watchdog = (ROOT / 'scripts/windows/ordax-agent-watchdog.ps1').read_text(encoding='utf-8')
        runtime_main = (ROOT / 'ordax_dev_agent/main.py').read_text(encoding='utf-8')
        self.assertIn('<LogonTrigger>', lifecycle)
        self.assertIn('<Interval>PT1M</Interval>', lifecycle)
        self.assertIn('<MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>', lifecycle)
        self.assertNotIn('Start-McpWatchdog', lifecycle)
        self.assertNotIn('$watchdog =', lifecycle)
        self.assertIn("command.extend(['-RestartTaskName', 'OrdaX MCP', '-RequireProductDispatchReadiness'])", runtime_main)
        self.assertIn('$runtime.product_dispatch_ready -eq $true', watchdog)
        self.assertIn('$transportState -eq "connected"', watchdog)
        self.assertIn('$readinessCode -eq "heartbeat_stale"', watchdog)
        self.assertIn('OrdaX MCP Verified Upgrade', watchdog)
        self.assertIn('RESTART_SKIP canonical MCP upgrade active', watchdog)
        self.assertIn('OrdaX MCP Verified Upgrade', lifecycle)
        self.assertIn('function Assert-DevArchive', lifecycle)
        self.assertIn('ordax.mcp-dev-upgrade/2', lifecycle)
        self.assertIn('Portable DEV archive expansion exceeds 1 GiB', lifecycle)
        self.assertIn("function Read-OwnerJsonDocument", lifecycle)
        self.assertIn("[IO.File]::ReadAllText($Path, [Text.Encoding]::UTF8)", lifecycle)
        self.assertIn("function Get-OwnerArchiveSha256", lifecycle)
        self.assertIn("$sha.ComputeHash($stream)", lifecycle)
        self.assertIn("[IO.FileShare]::Read", lifecycle)
        # Do not drop SHA-256 or weaken manifest validation for speed.
        # Package/transaction checks, prior committed archive proof, and external bootstrap controller.
        self.assertEqual(lifecycle.count("Get-OwnerArchiveSha256 -Path"), 7)
        self.assertNotIn("Get-FileHash -LiteralPath", lifecycle)
        self.assertNotIn("Get-Content -LiteralPath $journalPath -Raw", lifecycle)
        # Upgrade uses the same trusted embedded Python as the Runtime,
        # in one bounded child. No second background updater or unbounded
        # Task Scheduler .NET ZipFile extraction is permitted.
        self.assertIn("Join-Path $installRoot 'runtime\\python.exe'", lifecycle)
        self.assertIn("with zipfile.ZipFile(sys.argv[1]) as archive:", lifecycle)
        self.assertIn("ThreadPoolExecutor(max_workers=4)", lifecycle)
        self.assertIn("archive.extract(member, destination)", lifecycle)
        self.assertIn("$child.WaitForExit(480000)", lifecycle)
        self.assertIn("$child.Kill()", lifecycle)
        self.assertNotIn(
            "[IO.Compression.ZipFile]::ExtractToDirectory($ArchivePath,$Destination)",
            lifecycle,
        )
        self.assertIn('[IO.Directory]::Move($installRoot,$previous)', lifecycle)
        self.assertIn('[IO.Directory]::Move($previous,$installRoot)', lifecycle)
        self.assertNotIn('Inno installer process creation stalled before PID', lifecycle)
        self.assertIn("http://127.0.0.1:8765/readiness", lifecycle)
        self.assertIn("$status.local_dispatch_ready -eq $true", lifecycle)
        self.assertIn("$status.runtime.state -in @('ready','busy')", lifecycle)
        self.assertNotIn("http://127.0.0.1:8765/status", lifecycle)
        self.assertIn('Portable DEV archive changed during staging', lifecycle)
        self.assertIn('OrdaX-MCP-Dev-{0}.zip', lifecycle)
        self.assertIn('OrdaX-MCP-Dev-{0}.zip', builder)
        self.assertNotIn('-PassThru -Wait -ErrorAction Stop', lifecycle)
        self.assertIn('[IO.File]::Replace($tmp, $Path, $backup)', lifecycle)
        self.assertNotIn('[IO.File]::Replace($tmp, $Path, $null)', lifecycle)
        self.assertIn('Filename: "{app}\\{#RuntimeExe}"; Flags: nowait runhidden', installer)
        self.assertNotIn("OrdaX Dev Agent.lnk", installer)
        self.assertNotIn("Register-ScheduledTask", installer)
        self.assertNotIn("DeleteFile", installer)

    def test_verified_upgrade_quiesce_has_outer_process_deadline(self):
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(
            encoding="utf-8"
        )
        quiesce = lifecycle.split("function Invoke-QuiesceRoot {", 1)[1].split(
            "function Invoke-RegisterAndLaunch {", 1
        )[0]
        # An inner-loop TimeoutSeconds is not enough: individual Windows
        # process calls can hang, so the parent owns a hard child deadline.
        self.assertIn("ordax-upgrade-quiesce.ps1", quiesce)
        self.assertIn("-TimeoutSeconds 25", quiesce)
        self.assertIn("$child.WaitForExit(45000)", quiesce)
        self.assertIn("$child.Kill()", quiesce)
        self.assertIn("ReadToEndAsync()", quiesce)
        self.assertIn("ORDAX_MCP_QUIESCE_HARD_DEADLINE", quiesce)
        self.assertIn("ORDAX_UPGRADE_QUIESCED", quiesce)
        self.assertIn("ORDAX_MCP_QUIESCE_VERIFIED", quiesce)
        self.assertNotIn("& $powershell -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $script", quiesce)

    def test_portable_dev_extractor_reuses_private_python_with_bounded_parallel_files(self):
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(
            encoding="utf-8"
        )
        marker = "$extractCode = @'"
        self.assertIn(marker, lifecycle, "embedded Python extractor missing")
        code = lifecycle.split(marker, 1)[1].split("'@", 1)[0].strip()
        compiled = compile(code, "<ordax-dev-extractor>", "exec")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            archive = root / "source.zip"
            destination = root / "extracted"
            with zipfile.ZipFile(archive, "w") as compressed:
                for folder in range(5):
                    for file_number in range(8):
                        compressed.writestr(
                            f"folder-{folder}/nested/file-{file_number}.txt",
                            f"content-{folder}-{file_number}",
                        )
            finished = subprocess.run(
                [sys.executable, "-I", "-c", code, str(archive), str(destination)],
                capture_output=True, text=True, timeout=40, check=False,
            )
            self.assertEqual(finished.returncode, 0, finished.stderr)
            self.assertEqual(
                (destination / "folder-4/nested/file-7.txt").read_text(encoding="utf-8"),
                "content-4-7",
            )
            self.assertEqual(len(list(destination.rglob("*.txt"))), 40)

    def test_dev_upgrade_prepares_and_seals_files_before_scheduled_activation(self):
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(
            encoding="utf-8"
        )
        staging = lifecycle.split("    'Upgrade' {", 1)[1].split(
            "    'ReconcileUpgrade' {", 1
        )[0]
        activation = lifecycle.split("    'ApplyUpgrade' {", 1)[1]
        self.assertLess(
            staging.index("Assert-DevArchive -ArchivePath $staged -Commit $ExpectedCommit -Destination $expanded"),
            staging.index("Register-CanonicalTask -Name $upgradeTaskName"),
        )
        self.assertIn("schema = 'ordax.mcp-dev-upgrade/4'", staging)
        self.assertIn("ThreadPoolExecutor(max_workers=8)", lifecycle)
        self.assertIn("for attempt in range(4)", lifecycle)
        self.assertIn("ORDAX_STAGE_IO_ERROR=", lifecycle)
        self.assertIn("preparedTreeSha256 = $preparedDigest", staging)
        self.assertIn("Get-PreparedTreeDigest -Root $expanded", activation)
        self.assertIn("Prepared DEV stage changed before activation", activation)
        self.assertNotIn(
            "Assert-DevArchive -ArchivePath $package -Commit $journal.targetCommit -Destination $expanded",
            activation,
        )
        self.assertIn("Cannot reconcile an active canonical upgrade", lifecycle)
        self.assertIn("Interrupted upgrade has moved Runtime directories", lifecycle)
        reconciliation = lifecycle.split("    'ReconcileUpgrade' {", 1)[1].split(
            "    'ApplyUpgrade' {", 1
        )[0]
        self.assertIn("$journal.phase -notin @('staged','applying')", reconciliation)
        self.assertIn("$journal.targetCommit -cnotmatch", reconciliation)
        self.assertIn("Cannot reconcile an active canonical upgrade", reconciliation)
        self.assertIn("Canonical upgrade task belongs to a different transaction", reconciliation)
        self.assertIn("$installRoot + '.previous-dev'", reconciliation)
        self.assertIn("$journal.phase = 'recovery-required'", reconciliation)
        self.assertIn("original Runtime intact", reconciliation)

        marker = "$digestCode = @'"
        self.assertIn(marker, lifecycle)
        code = lifecycle.split(marker, 1)[1].split("'@", 1)[0].strip()
        compile(code, "<ordax-prepared-dev-tree-digest>", "exec")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stage = root / "prepared"
            (stage / "nested").mkdir(parents=True)
            for number in range(12):
                (stage / "nested" / f"file-{number}.txt").write_text(
                    f"payload-{number}", encoding="utf-8"
                )
            def fingerprint() -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, "-I", "-c", code, str(stage)],
                    capture_output=True, text=True, timeout=30, check=False,
                )
            first = fingerprint()
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertRegex(first.stdout.strip(), r"^[A-F0-9]{64}$")
            self.assertEqual(fingerprint().stdout, first.stdout)
            (stage / "nested" / "file-0.txt").write_text(
                "changed-content", encoding="utf-8"
            )
            changed = fingerprint()
            self.assertEqual(changed.returncode, 0, changed.stderr)
            self.assertNotEqual(changed.stdout, first.stdout)

    def test_dev_upgrade_releases_only_the_owned_scheduled_task_directory_lock(self):
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(
            encoding="utf-8"
        )
        # The long-lived Scheduled Task PowerShell process must never inherit
        # its current directory from the package root that must be renamed.
        self.assertIn(
            "Register-CanonicalTask -Name $taskName -Script $lifecycle "
            "-Operation Launch -WorkingDirectory $updatesRoot",
            lifecycle,
        )
        self.assertNotIn(
            "Register-CanonicalTask -Name $taskName -Script $lifecycle "
            "-Operation Launch -WorkingDirectory $installRoot",
            lifecycle,
        )

        # Recovery from an older installed task has to END that running
        # canonical task before its old working-directory handle can block
        # the atomic installRoot -> previous-dev move.
        self.assertIn(
            "if ($Action -eq 'End' -and $Name -cne $taskName)",
            lifecycle,
        )
        self.assertIn("'End' { @('/End','/TN',$Name) }", lifecycle)
        upgrade = lifecycle.split("    'ApplyUpgrade' {", 1)[1]
        owned_task_end = upgrade.index(
            "Invoke-CanonicalTaskAction -Name $taskName -Action End"
        )
        check_release = upgrade.index(
            "if (!$released)"
        )
        disable = upgrade.index(
            "Invoke-CanonicalTaskAction -Name $taskName -Action Disable"
        )
        preflight = upgrade.index("Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $expanded -PreflightOnly")
        quiesce = upgrade.index("Invoke-QuiesceRoot -Root $installRoot -VerifiedControllerRoot $expanded -PreserveVerifiedWorkers -ContinuityJournalPath $journalPath\n")
        rename = upgrade.index("[IO.Directory]::Move($installRoot,$previous)")
        self.assertLess(preflight, owned_task_end)
        self.assertLess(owned_task_end, check_release)
        self.assertLess(check_release, disable)
        self.assertLess(disable, quiesce)
        self.assertLess(quiesce, rename)
        self.assertIn(
            "Canonical MCP owner task did not release its running process",
            lifecycle,
        )

    def test_runtime_quiesce_only_tolerates_confirmed_exited_process_races(self):
        script = (
            ROOT / "scripts" / "windows" / "ordax-upgrade-quiesce.ps1"
        ).read_text(encoding="utf-8")
        self.assertIn("$actualStart -ne $process.StartTimeTicks", script)
        self.assertIn("Get-Process -Name $ownedProcessNames", script)
        self.assertNotIn("Get-CimInstance", script)
        self.assertIn("ORDAX_UPGRADE_IDENTITY_CHANGED", script)
        self.assertIn("ORDAX_UPGRADE_PROCESS_PATH_UNVERIFIED", script)
        self.assertIn(
            "Stop-Process -InputObject $handle -Force -ErrorAction Stop",
            script,
        )
        self.assertIn(
            'throw "ORDAX packaged processes are still running',
            script,
        )
        # A missing PID is benign; another process with the same PID must
        # never be killed. No global CIM query, which can stall the installer.
        self.assertIn("NoProcessFoundForGivenId,*", script)
        self.assertIn("Get-ExactProcessOrNull -TargetPid $pidValue", script)
        self.assertIn("$handle.StartTime.ToUniversalTime().Ticks", script)
        self.assertIn("Get-Process -Id $TargetPid -ErrorAction Stop", script)
        self.assertNotIn("Stop-Process -Name", script)
        self.assertNotIn("taskkill", script)
        self.assertNotIn("SilentlyContinue", script)

    @unittest.skipUnless(sys.platform == "win32", "Windows supervised PID identity probe")
    def test_quiesce_orphan_child_requires_process_identity_not_pid_only(self):
        # Real Windows kernel process metadata; no process stops, no user files
        # and no scheduled-task commands. Exercise the exact shipping helper.
        script = (
            ROOT / "scripts/windows/ordax-upgrade-quiesce.ps1"
        ).read_text(encoding="utf-8")
        helper = "function Assert-NoLiveOrphanSupervisedChild {" + script.split(
            "function Assert-NoLiveOrphanSupervisedChild {", 1
        )[1].split("function Assert-NoActiveSupervisedManagers {", 1)[0]
        powershell = r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
function Get-ExactProcessOrNull {
    param([int]$TargetPid)
    if ($TargetPid -ne $PID) { return $null }
    return Get-Process -Id $TargetPid -ErrorAction Stop
}
"""
        powershell += helper
        powershell += r"""
$live=Get-Process -Id $PID
$created=([DateTimeOffset]$live.StartTime.ToUniversalTime()).ToUnixTimeSeconds()
$receipt=[pscustomobject]@{
    process_id='12345678-1234-4234-8234-123456789012'
    state='running'
    child_pid=$PID
    running_at_unix=$created
    argv=@([string]$live.Path)
}
function Check([string]$Case) {
    try {
        Assert-NoLiveOrphanSupervisedChild -Record $receipt
        Write-Output ($Case + '=CLEAR')
    } catch {
        Write-Output ($Case + '=' + $_.Exception.Message)
    }
}
Check 'live_orphan'
$receipt.running_at_unix=$created-3600
Check 'reused_pid'
$receipt.running_at_unix=$created
$receipt.argv=@('relative-executable')
Check 'ambiguous_executable'
$receipt.argv=@([string]$live.Path)
$receipt.child_pid=99999999
Check 'exited_child'
"""
        completed = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive",
             "-ExecutionPolicy", "Bypass", "-Command", powershell],
            capture_output=True, text=True, timeout=25,
        )
        self.assertEqual(0, completed.returncode, completed.stdout + completed.stderr)
        self.assertIn(
            "live_orphan=ORDAX_UPGRADE_BLOCKED_ORPHAN_SUPERVISED_CHILD",
            completed.stdout,
        )
        self.assertIn("reused_pid=CLEAR", completed.stdout)
        self.assertIn(
            "ambiguous_executable=ORDAX_UPGRADE_SUPERVISOR_CHILD_IDENTITY_UNVERIFIED",
            completed.stdout,
        )
        self.assertIn("exited_child=CLEAR", completed.stdout)

    def test_upgrade_preflight_checks_orphan_children_before_quiesce(self):
        script = (
            ROOT / "scripts/windows/ordax-upgrade-quiesce.ps1"
        ).read_text(encoding="utf-8")
        supervisor = script.split("function Assert-NoActiveSupervisedManagers {", 1)[1]
        preflight = supervisor.split("Assert-NoActiveSupervisedManagers", 1)[0]
        self.assertIn("Assert-NoLiveOrphanSupervisedChild -Record $record", preflight)
        self.assertIn("ORDAX_UPGRADE_BLOCKED_ORPHAN_SUPERVISED_CHILD", script)
        self.assertIn("ORDAX_UPGRADE_SUPERVISOR_CHILD_IDENTITY_UNVERIFIED", script)
        self.assertLess(
            script.index("Assert-NoActiveSupervisedManagers -ObservedWorkers $observedWorkers"),
            script.index("Write-Output 'ORDAX_UPGRADE_SUPERVISOR_PREFLIGHT_CLEAR'"),
        )
        self.assertNotIn("Get-CimInstance", script)

    def test_normal_wizard_offers_explicit_connect_but_silent_install_never_opens_oauth(self):
        installer = INNO.read_text(encoding="utf-8")
        run_section = installer.split("[Run]", 1)[1].split("[Code]", 1)[0]
        entries = [
            line for line in run_section.splitlines()
            if line.strip().startswith('Filename: ')
        ]
        self.assertEqual(len(entries), 2, "One Runtime + one optional Owner GUI only")
        self.assertIn('Filename: "{app}\\{#RuntimeExe}"', entries[0])
        self.assertIn('Flags: nowait runhidden', entries[0])
        connect = entries[1]
        self.assertIn('Filename: "{app}\\runtime\\pythonw.exe"', connect)
        self.assertIn('Parameters: "-m ordax_dev_agent.owner_device_connect_gui"', connect)
        self.assertIn('Description: "Conectar este computador ao OrdaX MCP"', connect)
        for flag in ("postinstall", "nowait", "skipifsilent"):
            self.assertRegex(connect, r"\b" + flag + r"\b")
        self.assertNotIn("runhidden", connect)
        self.assertNotIn("shellexec", connect)
        self.assertNotIn("Unchecked", connect)
        # No standalone OAuth token injection, grant creation or duplicate
        # agent is performed directly by the Inno installer itself.
        self.assertNotIn("product_access_token", run_section)
        self.assertNotIn("owner_grants_cli", run_section)

    def test_candidate_is_proven_from_exact_main_without_rerunning_unrelated_changes(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("paths: &mcp_candidate_paths", workflow)
        self.assertIn("  push:\n    branches:\n      - main\n    paths: *mcp_candidate_paths", workflow)
        self.assertEqual(workflow.count("paths: &mcp_candidate_paths"), 1)
        self.assertEqual(workflow.count("paths: *mcp_candidate_paths"), 1)
        self.assertIn("  workflow_dispatch:", workflow)
        self.assertIn("group: ordax-mcp-candidate-${{ github.ref }}", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("permissions:\n  contents: read", workflow)
        # The MCP builder installs the entire package with pip, so the
        # GitHub trigger must track ALL package roots from the packaging
        # authority, not an incomplete list of selected Python entrypoints.
        package_config = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        packages = package_config["tool"]["setuptools"]["packages"]["find"]["include"]
        self.assertTrue(packages and all(p.endswith("*") for p in packages))
        expected_roots = {f'      - "{p}/**"' for p in packages}
        trigger_block = workflow.split(
            "paths: &mcp_candidate_paths", 1
        )[1].split("  # Only package-relevant changes", 1)[0]
        watched_roots = {
            line for line in trigger_block.splitlines()
            if line.strip().startswith("- ") and line.strip().endswith('/**"')
        }
        self.assertEqual(watched_roots, expected_roots)
        for changed_input in (
            "ordax_dev_agent/remote_protocol.py",
            "ordax_dev_agent/product_device_control_plane.py",
            "ordax_dev_agent/terminal_outbox.py",
            "ordax_dev_agent/models.py",
        ):
            root = changed_input.split("/", 1)[0]
            self.assertIn(f'      - "{root}*/**"', trigger_block)
        self.assertIn(
            '      - "scripts/windows/resolve-control-plane-provenance.py"',
            trigger_block,
        )
        self.assertNotIn('      - "docs/**"', trigger_block)
        self.assertNotIn('      - "tests/test_product_ingress_failover.py"', trigger_block)
        self.assertIn("runtime_source_commit -cne $env:GITHUB_SHA", workflow)
        self.assertIn("signed_public_release -ne $false", workflow)
        self.assertIn("retention-days: 3", workflow)
        self.assertNotIn("gh release create", workflow)

    def test_owner_dev_attestation_is_bound_to_main_and_smoke_tested_artifacts(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        job = workflow.split("  attest-mcp-owner-dev:", 1)[1]
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'", job)
        self.assertIn("      - mcp-windows-contract", job)
        self.assertIn("      - mcp-windows-installer", job)
        self.assertIn("id-token: write", job)
        self.assertIn("attestations: write", job)
        self.assertIn("ordax-mcp-dev-portable-", job)
        self.assertIn("ordax-mcp-windows-candidate-", job)
        self.assertIn("actions/attest-build-provenance@", job)
        self.assertIn("gh attestation verify", job)
        self.assertIn("--source-digest $env:GITHUB_SHA", job)
        self.assertIn("--signer-workflow ordaxsystems/ordax-runtime/.github/workflows/windows-mcp-candidate.yml", job)
        self.assertNotIn("gh release create", job)
        self.assertNotIn("Start-Process", job)

    def test_one_portable_dev_candidate_reuses_exact_runtime_stage(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        builder = BUILDER.read_text(encoding="utf-8")
        lifecycle = (ROOT / "scripts/windows/ordax-mcp-lifecycle.ps1").read_text(encoding="utf-8")
        self.assertIn("OrdaX-MCP-Dev-{0}.zip", builder)
        self.assertIn("[IO.Compression.ZipFile]::CreateFromDirectory(", builder)
        self.assertIn("ORDAX_MCP_DEV_ARCHIVE_SHA256", builder)
        self.assertIn("Verify portable DEV archive uses the exact Runtime stage", workflow)
        self.assertIn("ordax-mcp-dev-portable-", workflow)
        self.assertIn("ORDAX_MCP_PORTABLE_DEV_ARCHIVE=PASS", workflow)
        self.assertIn("Assert-DevArchive -ArchivePath", lifecycle)
        self.assertIn("ordax.mcp-dev-upgrade/2", lifecycle)
        self.assertIn("Invoke-RegisterAndLaunch -Root $installRoot", lifecycle)
        self.assertNotIn("Start-Process -FilePath $installer", lifecycle)

    def test_inno_compiler_version_and_authority_are_locked_once(self):
        lock = json.loads(INNO_COMPILER_LOCK.read_text(encoding="utf-8"))
        self.assertEqual(lock["schema"], "ordax.windows-inno-compiler-source/1")
        self.assertEqual(lock["version"], "6.7.4")
        self.assertEqual(lock["release_authority"], "jrsoftware/issrc")
        self.assertEqual(lock["publisher"], "Pyrsys B.V.")
        self.assertEqual(
            lock["url"],
            "https://github.com/jrsoftware/issrc/releases/download/"
            "is-6_7_4/innosetup-6.7.4.exe",
        )
        self.assertEqual(
            lock["sha256"],
            "a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c",
        )
        workflow = WORKFLOW.read_text(encoding="utf-8")
        builder = BUILDER.read_text(encoding="utf-8")
        self.assertIn('"packaging/windows/inno-compiler.lock.json"', workflow)
        self.assertIn("if ($sha -cne $lock.sha256)", workflow)
        self.assertIn("$sig.Status -ne 'Valid'", workflow)
        self.assertIn("$lock.publisher -cne 'Pyrsys B.V.'", workflow)
        self.assertIn("ORDAX_INNO_COMPILER_PINNED_RELEASE", workflow)
        self.assertIn("Pinned Inno Setup compiler executable is unexpectedly small", workflow)
        self.assertIn("Explicit pinned Inno Setup compiler is missing", builder)
        self.assertIn('[string]$InnoCompilerPath = ""', builder)

    def test_candidate_build_proof_is_real_windows_and_never_public_release(self):
        workflow = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("  pull_request:", workflow)
        self.assertIn("  workflow_dispatch:", workflow)
        self.assertIn("windows-latest", workflow)
        self.assertNotIn("choco install innosetup", workflow)
        self.assertIn("SHA-256 pinned official Inno Setup 6 compiler", workflow)
        self.assertIn("Official Inno Setup compiler Authenticode publisher invalid", workflow)
        self.assertIn("Official Inno Setup compiler SHA-256 mismatch", workflow)
        self.assertIn("-InnoCompilerPath", workflow)
        self.assertIn("build-ordax-mcp.ps1", workflow)
        self.assertIn("OrdaX-MCP-Setup-", workflow)
        self.assertIn("ordax-platform", workflow)
        self.assertIn("ref: ${{ steps.lock.outputs.commit }}", workflow)
        self.assertIn("validation-candidate", workflow)
        self.assertIn("runtime\\python.exe", workflow)
        self.assertIn("unins000.exe", workflow)
        self.assertIn("assert-runtime-package-capabilities.ps1", workflow)
        self.assertNotIn("release create", workflow)
        self.assertNotIn("windows-production-release", workflow)
        self.assertNotIn("ORDAX_STUDIO_APP_SOURCE", workflow)


if __name__ == "__main__":
    unittest.main()
