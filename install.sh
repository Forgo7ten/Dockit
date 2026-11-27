#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
用法: ./install.sh [--force] [SOURCE]

从本地源码目录或指定 Git 地址安装 dockit 到 uv 全局工具环境。
若当前 Shell 为 zsh，同时将补全脚本写入 ~/.local/share/zsh/completions/_dockit。

参数:
  --force     当 PATH 中存在 uv 工具目录之外的同名 dockit 可执行文件时，强制继续安装
  SOURCE      可选安装来源（本地目录或 Git URL，默认使用当前脚本所在仓库根目录）
  -h, --help  显示帮助信息
EOF
}

resolve_dir() {
  [ -n "$1" ] && CDPATH= cd -- "$1" 2>/dev/null && pwd -P
}

FORCE_OVERWRITE=0
POSITIONAL=()
while [ "$#" -gt 0 ]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --force) FORCE_OVERWRITE=1; shift ;;
    --) shift; POSITIONAL+=("$@"); break ;;
    -*) echo "error: 未知选项: $1" >&2; usage >&2; exit 1 ;;
    *) POSITIONAL+=("$1"); shift ;;
  esac
done

if [ "${#POSITIONAL[@]}" -gt 1 ]; then
  echo "error: 参数过多" >&2
  usage >&2
  exit 1
fi

SCRIPT_DIR="$(resolve_dir "$(dirname -- "${BASH_SOURCE[0]}")")"
if [ "${#POSITIONAL[@]}" -eq 1 ]; then
  INSTALL_SOURCE="${POSITIONAL[0]}"
else
  if [ ! -f "${SCRIPT_DIR}/pyproject.toml" ]; then
    echo "error: 未在 ${SCRIPT_DIR} 找到 pyproject.toml，请传入 SOURCE" >&2
    exit 1
  fi
  INSTALL_SOURCE="${SCRIPT_DIR}"
fi

if ! command -v uv >/dev/null 2>&1; then
  echo "error: 未检测到 uv，请先安装 uv (https://docs.astral.sh/uv/)" >&2
  exit 1
fi

UV_BIN_DIR="${UV_TOOL_BIN_DIR:-$(NO_COLOR=1 uv tool dir --bin 2>/dev/null || printf '%s' "${HOME}/.local/bin")}"
RESOLVED_UV_BIN_DIR="$(resolve_dir "${UV_BIN_DIR}" || printf '%s' "${UV_BIN_DIR}")"

if [ "${FORCE_OVERWRITE}" -eq 0 ]; then
  while IFS= read -r cmd_path; do
    [ -n "${cmd_path}" ] || continue
    cmd_dir="$(resolve_dir "$(dirname -- "${cmd_path}")" || dirname -- "${cmd_path}")"
    if [ "${cmd_dir}" != "${RESOLVED_UV_BIN_DIR}" ]; then
      echo "error: 检测到外部同名命令 'dockit': ${cmd_path}（uv 工具目录为 ${UV_BIN_DIR}）" >&2
      echo "为避免误覆盖其他程序，安装已中止；确认继续请执行: ./install.sh --force" >&2
      exit 1
    fi
  done < <(type -aP dockit 2>/dev/null || true)
fi

echo "正在安装 dockit 到 uv 全局工具环境: ${INSTALL_SOURCE}"
uv tool install --force --reinstall "${INSTALL_SOURCE}"

if [ -n "${ZSH_VERSION:-}" ] || [ "${SHELL##*/}" = "zsh" ]; then
  DOCKIT_BIN="${UV_BIN_DIR}/dockit"
  if [ ! -x "${DOCKIT_BIN}" ]; then
    DOCKIT_BIN="$(command -v dockit || true)"
  fi
  if [ -n "${DOCKIT_BIN}" ] && [ -x "${DOCKIT_BIN}" ]; then
    ZSH_COMP_DIR="${HOME}/.local/share/zsh/completions"
    mkdir -p "${ZSH_COMP_DIR}"
    _DOCKIT_COMPLETE=zsh_source "${DOCKIT_BIN}" > "${ZSH_COMP_DIR}/_dockit"
    echo "已写入 Zsh 补全脚本: ${ZSH_COMP_DIR}/_dockit"
  fi
fi

echo "安装完成。现在可在任意位置运行: dockit --help"
case ":${PATH}:" in
  *":${UV_BIN_DIR}:"*) ;;
  *) echo "提示: ${UV_BIN_DIR} 当前不在 PATH 中，可执行 'uv tool update-shell' 或将其加入 PATH。" ;;
esac
