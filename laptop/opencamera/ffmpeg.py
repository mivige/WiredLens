import shutil
import subprocess


def start(args: list[str], **kwargs) -> subprocess.Popen:
    exe = shutil.which("ffmpeg")
    if not exe:
        raise RuntimeError("FFmpeg was not found. Install it with: winget install Gyan.FFmpeg")
    return subprocess.Popen([exe, "-hide_banner", "-loglevel", "error", *args],
                            creationflags=subprocess.CREATE_NO_WINDOW, **kwargs)


def run(args: list[str]):
    p = start(["-nostdin", *args], stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
    errors = p.communicate()[1].decode(errors="replace").strip()
    if p.returncode:
        raise RuntimeError(f"FFmpeg failed: {errors}")
