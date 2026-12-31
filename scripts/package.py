"""Build Synology ZIPs from locally tagged and tested release images."""
import hashlib
import json
import subprocess
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.2.0"
OUT = ROOT / "dist" / "release" / VERSION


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
    compose = (ROOT / "compose.yaml").read_text().splitlines(keepends=True)
    compose = "".join(f"    image: {tag}\n    pull_policy: never\n"
                      if line.startswith("    image: ") else line for line in compose)
    output = OUT / (name + "-synology.zip")
    with zipfile.ZipFile(output, "w") as z:
        z.write(tar, tar.name)
        z.write(ROOT / "README.md", "README.md")
        z.writestr("compose.yaml", compose)
        z.write(ROOT / "config.example.yaml", "config/config.yaml")
        z.writestr("data/", "")
        z.writestr("storage/", "")
        z.writestr("backups/", "")
        z.writestr("安装说明.txt", (
            f"Repo Keeper {VERSION}  ·  {arch}\n\n"
            f"1. 用群晖 Container Manager 导入 {tar.name}。\n"
            "2. 在 compose.yaml 设置 RK_WEB_USER 和 RK_WEB_PASSWORD（至少 12 字符）。\n"
            "3. 新建纯文本文件 config/github_token，写入 GitHub 只读令牌。\n"
            "4. 确认运行用户可读取 config，并能写入 data 和 storage。\n"
            "5. 使用 compose.yaml 创建项目。默认从群晖 IP 的 12087 端口访问管理页。\n"
            "6. 可单独修改备份挂载的主机路径。将该目录下的 github/ 交给群晖同步。详细步骤见 README.md。\n"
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
