# Repo Keeper

按项目备份 GitHub 个人账号下的代码和历史。容器每天在北京时间 02:00 检查仓库，新项目自动加入，已有项目用本地裸镜像增量拉取。正式归档由群晖同步。FastAPI 管理后台与备份任务共用一个 Python 镜像及本地 SQLite 数据。

## 在群晖部署

1. 在 Container Manager 创建项目，使用仓库的 `compose.yaml`。镜像地址已写在 `image` 字段。私有镜像需先在 Container Manager 添加 ACR 登录凭据，或在群晖上执行 `docker login crpi-v2fmzydhnzmlpzjc.cn-shanghai.personal.cr.aliyuncs.com`。
2. 在群晖的 `compose.yaml` 中填写 `RK_WEB_USER` 和 `RK_WEB_PASSWORD`。用户名默认是 `admin`，密码至少 12 字符。仅在部署副本中填写真实密码，避免提交到 Git。
3. 准备下列目录。升级时沿用原来的三个挂载目录，保留已有备份和历史。镜像默认以 UID/GID `1000:1000` 运行，需能读取 `config/`，并写入 `data/` 和 `storage/`。如果现有文件归其他用户所有，可在 Compose 服务中直接填写对应的 `user: "UID:GID"`。

```sh
mkdir -p config data storage backups
cp -n config.example.yaml config/config.yaml
```

将 GitHub 的细粒度令牌填入 `config/github_token`，一行纯文本。备份个人账号全部现有及未来的仓库时，选择个人账号、All repositories 和 Contents 只读，保留 Metadata 只读。[GitHub 令牌文档](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens)

4. 拉取和启动项目。以后 ACR 构建完成后，用相同命令拉取新镜像并重新创建容器。

```sh
docker compose pull
docker compose run --rm repo-keeper list
docker compose up -d
```

5. 打开 `http://群晖IP:12087` 并登录。面板供可信内网使用，经反向代理访问时请使用 HTTPS。

容器默认使用镜像内可写的 `/tmp`。如果自行开启 `read_only: true`，需要为 `/tmp` 提供可写挂载。

## 群晖同步目录

Compose 将项目下的 `./backups` 挂载到容器的 `/work/backups`。要改用其他共享目录或硬盘，只改这行左侧的群晖路径，例如 `/volume2/github-backups:/work/backups`。请先创建目录并授予容器运行用户写入权限。`./storage` 可用于存放恢复结果，程序的镜像缓存和运行记录保存在 `./data`。

在群晖同步任务中选择该挂载目录下的 **`github/`**。默认路径为项目目录下的 `backups/github/`。使用上面的独立目录时，路径为 `/volume2/github-backups/github/`。

从旧版升级时，先拉取新版镜像。如果已有归档存放在 `./storage/backups`，可在停掉旧容器后将其中的 `github/` 复制到新目录，也可把挂载直接写成 `./storage/backups:/work/backups` 以继续使用原目录。

软件会在同一个挂载内的 `.staging/` 创建临时包，使校验完成的文件可以原子发布到 `github/`。同步范围只需覆盖 `github/` 内的 Bundle、清单、源码 ZIP 和所需 LFS 文件。

## 使用管理后台

- **备份概览**显示最近一次运行统计、最近 10 次备份趋势、当前任务和下次执行时间。点击 **立即检查并备份** 会立刻启动一次 GitHub 仓库检查，增量拉取变化并发布构建完成的归档，未变化的仓库跳过打包。页面显示任务排队、运行进度和历史记录。百度网盘或 OSS 的上传仍由群晖同步任务执行。
- **运行历史**支持分页和单次运行详情，包含每个仓库的结果、写入大小、耗时和运行日志。旧 JSON 报告仍可查看，详情会根据旧报告记录的结果还原可用日志。
- **定时设置**支持每天、每周或每隔数小时，时间按选定时区解释。设置保存在 `data/schedule.json`，优先于 `config.yaml` 或环境提供的初始时间。保存后从下一次计划时间执行。默认北京时间 02:00，首次启动会补跑最近一次到期任务。重启时错过多次计划只补跑最近的一次。
- 任务问题可在运行详情、`data/reports/` 或 `docker compose logs --tail=100 repo-keeper` 查看。命令行仍可使用 `docker compose run --rm repo-keeper run` 手动执行。自动和手动任务共用同一个运行锁。
- 如果只需要命令行调度，可让容器执行 `serve`，或使用群晖任务计划调用 `run`。同一份数据目录建议只启用一个调度服务。

## 从源码构建

```sh
docker build --platform linux/amd64 -t repo-keeper:1.2.0-amd64 .
docker save -o repo-keeper-1.2.0-amd64.tar repo-keeper:1.2.0-amd64
```

ARM64 主机替换命令中的架构。群晖离线导入对应的 tar 镜像后，直接把 Compose 的 `image` 改为导入的本地标签，并添加 `pull_policy: never`。本地同时构建两种架构后可运行 `python3 scripts/package.py` 生成安装包，包内 Compose 已设置对应的本地镜像。凭据、运行数据和备份不进入构建上下文。

本地开发环境支持 Python 3.9+、Git、Git LFS 和时区数据，适用于 Linux/macOS。

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m unittest -v
.venv/bin/python -m repo_keeper --help
.venv/bin/python -m repo_keeper --root . list
```

## 配置和结果

配置项见 [config.example.yaml](config.example.yaml)。时间字符串请加引号。默认并发 2，Git 或 API 暂时失败最多重试 3 次。每次 Git 子进程超时 1 小时。空间下限是预检阈值，请另预留打包、校验和并发任务所需的临时空间。

- 默认覆盖令牌可见的自有仓库，包括归档、Fork 和私有项目。令牌未授权的私有仓库可能无法发现。extra_repos 只适用于同一令牌可读的额外项目。空仓库只记录状态。列表分页失败时本轮终止。已知项目消失时报告 missing 并保留本地副本。
- 每个项目在备份挂载内的目录形如 `github/owner/name--123456/`。按数字 ID 识别改名。默认保留 3 次变化的完整 Bundle 及清单，keep 设为 0 可关闭历史轮换。额外保留 1 份默认分支 ZIP，由 zip 和 zip_exclude 控制。每次新的 Git 版本都需要按整包估算同步量。
- JSON 清单最后发布。云端可能先看到清单，下载后请先校验。检查归档时会读取完整文件，未变化的文件不重写。新包发布前进行 Git 镜像恢复和 fsck，每隔 audit_days 再复查当前版本。
- Git LFS 原件单独放入 lfs-*.tar，清单引用的对象包需一并保存。ZIP 可能包含指针或受 export-ignore 影响。子模块仅检查默认分支的固定提交能否在已备份的目标仓库中找到，无法识别的 URL 会告警。子模块需单独恢复。平台上的议题、讨论、Wiki、发行附件、未推送的内容及两次运行间已经删除的提交不保证覆盖。
- `data/` 包含镜像、SQLite 状态和运行报告。同步任务无需包含 `config/`、`data/` 或临时归档。报告含项目名，保持私有。备份为未加密的标准文件，历史中也可能有敏感信息。按需要在群晖配置加密、独立版本保留和告警。应用无法确认云端上传完成或防止同步工具传播删除。

## 离线恢复

将选定项目的 JSON、同名 Bundle 和清单中列出的 LFS 包放在同一目录，保留文件名。历史 ZIP 可以缺省。以下命令无需账号令牌、原始仓库和运行数据库。把示例路径换成实际清单路径，输出必须是新目录。

```sh
manifest=/work/backups/github/owner/name--123456/20261231T020000000000Z.json
docker compose run --rm repo-keeper verify "$manifest"
docker compose run --rm repo-keeper restore "$manifest" /work/storage/restored/project
docker compose run --rm repo-keeper restore "$manifest" /work/storage/restored/project.git --mirror
```

普通恢复会检出默认分支并还原 LFS 文件，保留其他分支和标签，没有指向 GitHub 的推送地址。镜像恢复用于迁移和完整引用检查。verify 默认检查恢复所需的文件，附加 `--zip` 可检查清单中的源码 ZIP。SHA-256 用于检测文件损坏，请从可信位置获取清单。恢复空间不足时换一个空目录重新执行。

只需查看最新源码时直接解压 ZIP 即可。没有 LFS 的普通仓库也可直接执行 `git clone 文件名.bundle 新目录`。
