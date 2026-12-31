"""Build Synology ZIPs from locally tagged and tested release images."""
import hashlib
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist" / "release"
VERSION = "1.0.0"


def package(arch):
    tag = f"repo-keeper:{VERSION}-{arch}"
    name = tag.replace(":", "-")
    tar = OUT / (name + ".tar")
    subprocess.run(["docker", "save", "--platform", "linux/" + arch,
                    "-o", str(tar), tag], check=True)
    with tarfile.open(tar) as image:
        manifest, = json.load(image.extractfile("manifest.json"))
        config = json.load(image.extractfile(manifest["Config"]))
        if tag not in manifest["RepoTags"] or config["architecture"] != arch:
            raise ValueError("Wrong Docker image or architecture")
    env = (ROOT / ".env.example").read_text().replace("RK_ARCH=amd64", "RK_ARCH=" + arch)
    output = OUT / (name + "-synology.zip")
    with zipfile.ZipFile(output, "w") as z:
        z.write(tar, tar.name)
        z.write(ROOT / "README.md", "README.md")
        z.write(ROOT / "compose.yaml", "compose.yaml")
        z.write(ROOT / "config.example.yaml", "config/config.yaml")
        z.writestr(".env", env)
        z.writestr("data/", "")
        z.writestr("storage/", "")
        z.writestr("安装说明.txt", (
            f"Repo Keeper {VERSION}  ·  {arch}\n\n"
            f"1. 用群晖 Container Manager 导入 {tar.name}。\n"
            "2. 显示隐藏文件，按群晖实际运行账号设置 .env 内的 PUID、PGID。\n"
            "3. 新建纯文本文件 config/github_token，写入 GitHub 只读令牌。\n"
            "4. 确认运行账号能读 config，能写 data 和 storage。\n"
            "5. 使用 compose.yaml 创建项目。首次启动自动执行备份。\n"
            "6. 仅将 storage/backups 交给群晖同步。详细步骤及恢复方法见 README.md。\n"
        ))
    with zipfile.ZipFile(output) as z:
        if z.testzip() is not None:
            raise ValueError("Damaged ZIP")
    return [output, tar]


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    artifacts = [file for arch in ("amd64", "arm64") for file in package(arch)]
    with (OUT / "SHA256SUMS").open("w") as checksums:
        for file in artifacts:
            digest = hashlib.sha256(file.read_bytes()).hexdigest()
            print(digest, file.name, sep="  ", file=checksums)
