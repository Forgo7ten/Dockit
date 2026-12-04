# General Ubuntu 22.04 (`general/ubuntu22`)

基于 `ubuntu:22.04` 的基础交互环境，预装 `git`、`vim`、`curl`、`wget`、`sudo` 与 `ca-certificates`，并为默认非 root 用户配置免密 `sudo`。将 `${DOCKIT_PROJECT_DIR}`（目录模式下为宿主机项目根目录，全局模式下为 `<data-dir>/workspaces/<instance-key>` 专属托管工作区）挂载到容器内 `/data/workspace`（同时创建 `~/workspace -> /data/workspace` 软链接），默认以与宿主机同 UID/GID 的非 root 用户 `orz` 运行（构建期可通过环境变量 `DOCKIT_USER` 覆盖），不默认挂载宿主机主目录、SSH、Git 配置或编译缓存。

## 使用方式

```bash
# 目录模式（默认实例 / 同一源码目录命名实例）
dockit -p general/ubuntu22
dockit -n exp1 -p general/ubuntu22
dockit exec -p general/ubuntu22 -- id

# 全局模式（全局默认实例 / 全局命名实例）
dockit -g -p general/ubuntu22
dockit -gn exp1 -p general/ubuntu22
dockit workspace -g -p general/ubuntu22 --ensure

# 查看状态、显式重建与清理容器
dockit status -p general/ubuntu22
dockit shell -p general/ubuntu22 --rebuild
dockit down -p general/ubuntu22
```

若本机没有其他名为 `ubuntu22` 的 Profile，可简写为 `-p ubuntu22`；也可在项目根目录执行 `dockit init -p ubuntu22` 绑定后直接运行 `dockit`（参数 `-p`/`-g`/`-n` 写在子命令前后均可）。

镜像默认启用 `LANG=C.UTF-8`，默认用户名为 `orz`（仅在 `Dockerfile` 的 `ARG DOCKIT_USER=orz` 中定义，支持通过宿主机环境变量或 `--env-file` 传入 `DOCKIT_USER` 覆盖）。构建阶段若遇到宿主机 GID 已存在（如 macOS 默认 `GID=20`）会自动复用该用户组；若基础镜像已存在同 UID 的非 root 占位用户（如更换为 `ubuntu:24.04` 基础镜像时的 `UID=1000`）会自动调整为 `DOCKIT_USER`，保持容器内 UID/GID 与宿主机一致。若宿主机以 root（`UID=0`）运行，构建会报错退出，可通过设置环境变量 `DOCKIT_UID` / `DOCKIT_GID` 指定非零 UID/GID。

## 手工验证命令（不依赖 Dockit CLI）

在当前目录中指定一个已存在的测试目录与独立项目名，可直接用原生 `docker compose` 验证配置：

```bash
export DOCKIT_PROJECT_DIR=/absolute/path/to/test-workspace
export DOCKIT_UID=$(id -u)
export DOCKIT_GID=$(id -g)
docker compose -p dockit-template-test config
docker compose -p dockit-template-test up -d --no-recreate
docker compose -p dockit-template-test exec dev id
docker compose -p dockit-template-test exec dev touch /data/workspace/.dockit-test
docker compose -p dockit-template-test up -d --no-recreate
docker compose -p dockit-template-test up -d --build --force-recreate
docker compose -p dockit-template-test exec dev test -f /data/workspace/.dockit-test
docker compose -p dockit-template-test down
```

## 验证记录

- 已在 Linux (`amd64`) 环境完成静态协议检查与 `docker compose config` 配置展开校验；
- macOS、Windows 原生、WSL 与 `arm64` 架构需在对应目标环境实测确认。
