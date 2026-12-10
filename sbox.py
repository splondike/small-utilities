#!/usr/bin/env python3

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import threading


CLI_PATH = Path(__file__).resolve()
TEMPLATE_DIR = CLI_PATH.parent / "sbox-templates"


def _path_hash(path):
    return hashlib.sha256(os.fsencode(path)).hexdigest()[:8]


def _default_name(directory):
    stem = re.sub(r"[^a-zA-Z0-9_]+", "-", directory.name).lstrip("-_")
    return f"{stem[:114].rstrip('-') or 'root'}-{_path_hash(directory)}-sbox"


def _container_engine():
    engines = [engine for engine in ("docker", "podman") if shutil.which(engine)]
    if not engines:
        raise RuntimeError("install Docker or Podman to build a VM template")
    if len(engines) == 2:
        try:
            subprocess.run(
                ["docker", "info"], stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, check=True, timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            return "podman"
    return engines[0]


def _config_file(stem, suffix):
    override = TEMPLATE_DIR / f"{stem}.gitignored.{suffix}"
    return override if override.is_file() else TEMPLATE_DIR / f"{stem}.{suffix}"


def _template_files(template):
    dockerfile = _config_file(template, "Dockerfile")
    smolfile = _config_file(template, "smolfile")
    for path in (dockerfile, smolfile):
        if not path.is_file():
            raise RuntimeError(f"template file not found: {path}")
    return dockerfile, smolfile


def _image_archive(dockerfile, rebuild):
    digest = hashlib.sha256(dockerfile.read_bytes()).hexdigest()
    cache_dir = Path.home() / ".cache" / "sbox"
    archive = cache_dir / f"{digest}.tar"
    if rebuild or not archive.is_file():
        cache_dir.mkdir(parents=True, exist_ok=True)
        engine = _container_engine()
        image = f"smolmachines-template:{digest}"
        build_flags = ["--no-cache"] if rebuild else []
        subprocess.run(
            [engine, "build", *build_flags, "-f", dockerfile, "-t", image, TEMPLATE_DIR],
            stdout=sys.stderr, check=True,
        )
        # Publish the archive only after save succeeds.
        with tempfile.TemporaryDirectory(prefix="smol-image-", dir=cache_dir) as directory:
            pending = Path(directory) / "image.tar"
            subprocess.run([engine, "save", "-o", pending, image], stdout=sys.stderr, check=True)
            pending.replace(archive)
    return archive


def _machine_target(name, cwd):
    smolvm = shutil.which("smolvm")
    if smolvm is None:
        raise RuntimeError("smolvm not found on PATH")
    return [smolvm, "machine"], name if name is not None else _default_name(cwd)


def _running_machine(machine, name):
    result = subprocess.run(
        [*machine, "ls", "--json"], capture_output=True, text=True, check=True, timeout=10,
    )
    records = json.loads(result.stdout)
    if not isinstance(records, list) or any(
        not isinstance(record, dict) or not isinstance(record.get("state"), str)
        for record in records
    ):
        raise ValueError("unexpected smolvm machine list format")
    return next((
        record for record in records
        if record.get("name") == name and record["state"].lower() in {"running", "unreachable", "frozen"}
    ), None)


def _watch_services(smolvm, name, script, lock_base):
    machine = [smolvm, "machine"]
    initial = _running_machine(machine, name)
    if initial is None:
        return
    pid = initial.get("pid")
    if not isinstance(pid, int) or pid <= 0:
        pid = None
    with open(f"{lock_base}.{pid or 'unknown'}.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return  # Another run already started services for this VM process.

        services = subprocess.Popen(["sh", script], start_new_session=True)
        finished = threading.Event()

        def poll():
            while not finished.wait(1):
                try:
                    current = _running_machine(machine, name)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    print(f"Unable to check VM {name!r}: {error}", file=sys.stderr)
                    continue  # A failed status check does not mean the VM stopped.
                if current is not None and (pid is None or current.get("pid") == pid):
                    continue
                if not finished.is_set():
                    try:
                        os.killpg(services.pid, signal.SIGINT)
                    except ProcessLookupError:
                        pass
                return

        watcher = threading.Thread(target=poll)
        watcher.start()
        try:
            services.wait()
        finally:
            finished.set()
            watcher.join()


def _start_services(machine, name, script, cwd, env):
    directory = Path.home() / ".cache" / "sbox" / "services"
    directory.mkdir(parents=True, exist_ok=True)
    base = directory / hashlib.sha256(os.fsencode(name)).hexdigest()
    # Keep the supervisor alive after the guest command exits, without holding its terminal open.
    with base.with_suffix(".log").open("a") as log:
        subprocess.Popen(
            [sys.executable, CLI_PATH, "_watch-services", machine[0], name, script, base],
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def _run(args):
    template = args.template_name
    if not template or template in {".", ".."} or Path(template).name != template:
        raise RuntimeError("--template-name must be a filename stem")
    cwd = Path.cwd()
    machine, name = _machine_target(args.name, cwd)
    machines = subprocess.check_output([*machine, "ls", "--quiet"], text=True)
    create = name not in machines.splitlines()
    if create or args.rebuild:
        dockerfile, smolfile = _template_files(template)
        archive = _image_archive(dockerfile, args.rebuild)
        if create:
            subprocess.run(
                [*machine, "create", f"--name={name}", "--smolfile", smolfile, "--image", archive],
                stdout=sys.stderr, check=True,
            )
    subprocess.run([*machine, "start", f"--name={name}"], stdout=sys.stderr, check=True)

    env = {**os.environ, "SBOX_CLI_PATH": str(CLI_PATH), "SBOX_MACHINE_NAME": name}
    hook = _config_file(f"{template}-post", "sh")
    if hook.is_file():
        hook_env = {**env, "SBOX_MACHINE_CREATED": "1" if create else "0"}
        subprocess.run(["sh", hook], cwd=cwd, env=hook_env, check=True)
    services = _config_file(f"{template}-services", "sh")
    if services.is_file():
        _start_services(machine, name, services, cwd, env)

    command = args.command
    if command[:1] == ["--"]:
        command = command[1:]
    flags = ["-i"]
    if sys.stdin.isatty() and sys.stdout.isatty():
        flags.append("-t")
    os.execv(machine[0], [*machine, "exec", f"--name={name}", *flags, "--", *(command or ["sh"])])


def _stop(args):
    machine, name = _machine_target(args.name, Path.cwd())
    subprocess.run([*machine, "stop", f"--name={name}"], check=True)


def _delete(args):
    machine, name = _machine_target(args.name, Path.cwd())
    flags = ["--force"] if args.force else []
    subprocess.run([*machine, "delete", f"--name={name}", *flags], check=True)


def _delete_all(args):
    machine, _ = _machine_target(None, Path.cwd())
    names = subprocess.check_output([*machine, "ls", "--quiet"], text=True).splitlines()
    for name in names:
        if name.endswith("-sbox"):
            subprocess.run([*machine, "delete", f"--name={name}", "--force"], check=True)


def _rpc(args):
    # I chose the method here for the comms channel instead of
    # https://www.smolmachines.com/docs/local/machine-lifecycle-cli-reference#publish-a-unix-socket
    # The reason is this doesn't require you to specify the socket path at
    # machine creation time. The disadvantage is we need a netcat that supports
    # unix sockets on the guest. But that's OK because it's how the guest
    # messages us anyway.
    machine, name = _machine_target(args.name, Path.cwd())
    idx = 0
    stdout_lock = threading.Lock()
    with tempfile.TemporaryDirectory() as tmpdir:
        while True:
            idx += 1
            proc = subprocess.Popen([
                *machine,
                "exec",
                "-i",
                f"--name={name}",
                "--",
                "nc",
                "-l",
                "-U",
                args.guest_socket
            ], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            command = proc.stdout.readline().strip().decode()
            proc.stdout.close()
            threading.Thread(
                target=_handle_rpc,
                args=(args, proc, command, Path(tmpdir) / f"rpc_{idx}.fifo", stdout_lock),
                daemon=True,
            ).start()


def _handle_rpc(args, proc, command, fifo_path, stdout_lock):
    try:
        if args.handler_script:
            # Execute a script to handle the RPC from the server
            try:
                result = subprocess.run(
                    [args.handler_script, *shlex.split(command)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                )
                output = result.stdout
            except (OSError, ValueError) as error:
                print(f"handler failed: {error}", file=sys.stderr)
                output = b""
            proc.stdin.write(output)
        else:
            # Emit RPC to stdout so we can process it using an inline while
            # loop
            os.mkfifo(fifo_path)
            try:
                with stdout_lock:
                    sys.stdout.write(str(fifo_path) + "\n")
                    sys.stdout.write(command + "\n")
                    sys.stdout.flush()
                with open(fifo_path, "rb") as fh:
                    proc.stdin.write(fh.read())
            finally:
                fifo_path.unlink(missing_ok=True)
    except OSError as error:
        print(f"rpc failed: {error}", file=sys.stderr)
    finally:
        try:
            proc.stdin.flush()
            proc.stdin.close()
        except OSError:
            pass
        # Unfortunately we don't have a reliable signal right now to know when
        # transmission is complete, so just assume it takes less than 500ms.
        time.sleep(0.5)
        proc.send_signal(signal.SIGINT)
        proc.wait()


def main():
    parser = argparse.ArgumentParser(description="Manage local smolmachines VMs.")
    subparsers = parser.add_subparsers(dest="subcommand", required=True)
    run = subparsers.add_parser("run", help="Run a command in a persistent VM.")
    run.add_argument("--name", help="VM name (default: current directory name, path hash, and -sbox suffix).")
    run.add_argument(
        "--template-name", default="default",
        help="Template for new VMs and optional post-start and services scripts (default: default).",
    )
    run.add_argument(
        "--rebuild", action="store_true",
        help="Rebuild the template image without cached layers and refresh its archive. Does not recreate existing VMs.",
    )
    run.add_argument("command", nargs=argparse.REMAINDER, help="Guest command and arguments (default: sh).")
    run.set_defaults(handler=_run)
    stop = subparsers.add_parser("stop", help="Stop a VM without deleting it.")
    stop.add_argument("--name", help="VM name (default: current directory name, path hash, and -sbox suffix).")
    stop.set_defaults(handler=_stop)
    delete = subparsers.add_parser("delete", help="Permanently delete a VM and its data.")
    delete.add_argument("--name", help="VM name (default: current directory name, path hash, and -sbox suffix).")
    delete.add_argument("--force", action="store_true", help="Skip the confirmation prompt.")
    delete.set_defaults(handler=_delete)
    delete_all = subparsers.add_parser("delete-all", help="Permanently delete all VMs with the -sbox suffix.")
    delete_all.set_defaults(handler=_delete_all)
    rpc = subparsers.add_parser("rpc", help="Run an RPC command.")
    rpc.add_argument("--guest-socket", default="/run/host.sock")
    rpc.add_argument("--name", help="VM name (default: current directory name, path hash, and -sbox suffix).")
    rpc.add_argument(
        "handler_script", nargs="?",
        help="Script run with the guest's command (shell-split) as arguments; its stdout is returned to the guest.",
    )
    rpc.set_defaults(handler=_rpc)
    args = parser.parse_args()
    try:
        args.handler(args)
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError):
            return error.returncode if error.returncode > 0 else 128 - error.returncode
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["_watch-services"]:
        _watch_services(*sys.argv[2:])
    else:
        sys.exit(main())
