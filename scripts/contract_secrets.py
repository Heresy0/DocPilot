"""Generate untracked credentials for a fresh, isolated deployment."""
from pathlib import Path
import argparse
import secrets


def create(directory):
    directory = directory.resolve()
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    settings = []
    for field, n in (("OBJECT_ADMIN", 9), ("OBJECT_PASSWORD", 24), ("OBJECT_ACCESS", 9),
                     ("OBJECT_SECRET", 24), ("CACHE_KEY", 32), ("DASHBOARD_PASSWORD", 22)):
        path = directory / (field.lower() + ".key")
        with path.open("xb") as stream:
            stream.write(secrets.token_hex(n).encode("ascii"))
        # Docker Compose file secrets must also be readable by the image's non-root user.
        # The parent is private on POSIX; the host account controls the directory ACL on Windows.
        path.chmod(0o444)
        settings.append(f'CONTRACT_{field}_FILE="{path.as_posix()}"')
    (directory / "services.env").write_text("\n".join(settings) + "\n", encoding="utf-8", newline="\n")
    return directory / "services.env"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="只为新环境生成专用凭据，已存在时停止")
    parser.add_argument("--directory", type=Path, default=Path(".secrets/contracts"))
    print(create(parser.parse_args().directory))
