# Repo Keeper

按项目备份 GitHub 个人账号下的代码和历史。容器每天在北京时间 02:00 检查仓库，新项目自动加入，已有项目用本地裸镜像增量拉取。只把 `storage/backups/` 交给群晖同步。无需数据库服务和入站端口。

## 在群晖安装

1. 在群晖安装 Container Manager。通过 SSH 执行 `uname -m` 确认平台。Intel/AMD 的 `x86_64` 对应 `amd64`，`aarch64` 对应 `arm64`。本项目未提供 32 位镜像。
2. 将对应架构的部署包解压至例如 `/volume1/docker/repo-keeper`，在 Container Manager 的映像页面导入其中的 `.tar` 文件。也可在解压目录执行 `docker load -i repo-keeper-1.0.0-amd64.tar`。ARM 主机替换文件名中的架构。
3. 使用包内的 `.env`，按运行账号执行 `id -u` 和 `id -g` 的结果修改 PUID、PGID。确保该账号可读 config，可写 data 和 storage，群晖同步任务可读 backups。程序生成文件默认只允许属主访问。若从源码安装，先按下节构建，复制 `.env.example` 为 `.env`，核对 RK_ARCH。
4. 创建配置和凭据。部署包已经提供 `config/config.yaml`。从源码安装时先执行以下命令，已有配置请保留。

```sh
mkdir -p config data storage
cp -n config.example.yaml config/config.yaml
```

在 [GitHub 新建细粒度令牌](https://github.com/settings/personal-access-tokens/new)，选择个人账号、All repositories 和 Contents 只读，保留 Metadata 只读。将令牌单独写入 `config/github_token`，只有令牌一行，不带引号。限制该文件的读取权限并留意到期时间。无需为备份授予写入权限。可参考 [GitHub 令牌文档](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens) 和 [仓库列表接口](https://docs.github.com/en/rest/repos/repos#list-repositories-for-the-authenticated-user)。

5. 在项目根目录使用下列命令，或在 Container Manager 中以现有 `compose.yaml` 创建项目。首次安装建议先核对列表，尤其是私有仓库，再启动常驻服务。

```sh
docker compose config --quiet
docker compose run --rm repo-keeper list
docker compose up -d
docker compose logs -f --tail=50
```

首次启动会补跑最近一次到期任务，随后每日一次。已经手动运行过当期任务时不会重复补跑。修改配置后重启服务，新令牌可直接替换文件。失败时查阅日志和 `data/reports/*.json`，修复后用 `docker compose run --rm repo-keeper run` 立即重试。常驻进程会在下个计划时间继续，进程存活本身不代表最近的备份成功。

如使用群晖任务计划，只需定时在项目根目录执行 `docker compose run --rm repo-keeper run`，无需启动常驻服务。同一个 data 目录中有进程锁。

## 从源码构建

```sh
cp -n .env.example .env
# 按平台修改 .env，下面以 x86_64 为例
docker build --platform linux/amd64 -t repo-keeper:1.0.0-amd64 .
docker save -o repo-keeper-1.0.0-amd64.tar repo-keeper:1.0.0-amd64
```

镜像使用 Alpine、Python、PyYAML、Git 和 Git LFS。Compose 只使用本地镜像。更换平台时同步修改构建平台、标签和 .env。备份文件、凭据和镜像包不会加入构建上下文。

本地开发环境支持 Python 3.9+、Git、Git LFS 和时区数据，适用于 Linux/macOS。

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
.venv/bin/python -m repo_keeper --help
.venv/bin/python -m repo_keeper --root . list
```

## 配置和结果

配置项见 [config.example.yaml](config.example.yaml)。可通过容器环境变量 RK_ 加大写键名覆盖，例如 RK_WORKERS=1。Compose 的 .env 仅用于替换 compose.yaml 中引用的变量。时间字符串请加引号。默认并发 2，Git 或 API 暂时失败最多重试 3 次。每次 Git 子进程超时 1 小时。空间下限是预检阈值，请另预留打包、校验和并发任务所需的临时空间。

- 默认覆盖令牌可见的自有仓库，包括归档、Fork 和私有项目。令牌未授权的私有仓库可能无法发现。extra_repos 只适用于同一令牌可读的额外项目。空仓库只记录状态。列表分页失败时本轮终止。已知项目消失时报告 missing 并保留本地副本。
- 每个项目的目录形如 `storage/backups/github/owner/name--123456/`。按数字 ID 识别改名。默认保留 3 次变化的完整 Bundle 及清单，keep 设为 0 可关闭历史轮换。额外保留 1 份默认分支 ZIP，由 zip 和 zip_exclude 控制。每次新的 Git 版本都需要按整包估算同步量。
- JSON 清单最后发布。云端可能先看到清单，下载后请先校验。检查归档时会读取完整文件，未变化的文件不重写。新包发布前进行 Git 镜像恢复和 fsck，每隔 audit_days 再复查当前版本。
- Git LFS 原件单独放入 lfs-*.tar，清单引用的对象包需一并保存。ZIP 可能包含指针或受 export-ignore 影响。子模块仅检查默认分支的固定提交能否在已备份的目标仓库中找到，无法识别的 URL 会告警。子模块需单独恢复。平台上的议题、讨论、Wiki、发行附件、未推送的内容及两次运行间已经删除的提交不保证覆盖。
- `data/` 包含镜像、SQLite 状态和运行报告。不要同步 config、data 或 storage/staging。报告含项目名，保持私有。备份为未加密的标准文件，历史中也可能有敏感信息。按需要在群晖配置加密、独立版本保留和告警。应用无法确认云端上传完成或防止同步工具传播删除。

## 离线恢复

将选定项目的 JSON、同名 Bundle 和清单中列出的 LFS 包放在同一目录，保留文件名。历史 ZIP 可以缺省。以下命令无需账号令牌、原始仓库和运行数据库。把示例路径换成实际清单路径，输出必须是新目录。

```sh
manifest=/work/storage/backups/github/owner/name--123456/20261231T020000000000Z.json
docker compose run --rm repo-keeper verify "$manifest"
docker compose run --rm repo-keeper restore "$manifest" /work/storage/restored/project
docker compose run --rm repo-keeper restore "$manifest" /work/storage/restored/project.git --mirror
```

普通恢复会检出默认分支并还原 LFS 文件，保留其他分支和标签，没有指向 GitHub 的推送地址。镜像恢复用于迁移和完整引用检查。verify 默认检查恢复所需的文件，附加 `--zip` 可检查清单中的源码 ZIP。SHA-256 用于检测文件损坏，请从可信位置获取清单。恢复空间不足时换一个空目录重新执行。

只需查看最新源码时直接解压 ZIP 即可。没有 LFS 的普通仓库也可直接执行 `git clone 文件名.bundle 新目录`。
