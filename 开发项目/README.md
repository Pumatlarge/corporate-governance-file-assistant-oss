# 公司治理文件助手（开发项目）

本目录保存程序源码、脱敏模板、自动化测试和构建脚本。可生成董事会、独立董事专门会议、各专门委员会、主持词以及股东会决议和会议记录文件。

## 目录结构

- `backend`：FastAPI 后端、数据管理和 Word 文件生成逻辑
- `frontend`：React/TypeScript 前端源码
- `会议文件模板-脱敏版`：内置脱敏 Word 模板
- `assets`：程序图标等静态资源
- `installer`：Windows 安装程序配置
- `scripts`：环境安装、开发启动和打包脚本
- `tests`：自动化回归测试
- `docs`：开发及模板说明

发布文件不保存在本目录，统一输出到同级的 `../发布版本`。

## 初始化开发环境

在本目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\安装环境.ps1
```

该脚本会根据 `requirements.txt` 和 `frontend/pnpm-lock.yaml` 重建 Python 与前端依赖。

## 启动开发模式

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\开发模式.ps1
```

## 构建发布版本

先构建便携版，再构建安装版：

安装版构建需要本机安装 NSIS 3.x；便携版构建依赖由 `安装环境.ps1` 安装。

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\构建Windows版.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\构建安装版.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\构建服务器文件夹版.ps1
```

构建结果写入：

- `../发布版本/便携版/程序`
- `../发布版本/便携版/CorporateGovernanceFileAssistant-Portable-v1.1.0.zip`
- `../发布版本/安装版/CorporateGovernanceFileAssistant-Setup-v1.1.0.exe`
- `../发布版本/服务器文件夹版/CorporateGovernanceFileAssistant-Server-v1.1.0`
- `../发布版本/服务器文件夹版/CorporateGovernanceFileAssistant-Server-v1.1.0.zip`

## Windows服务器文件夹版

服务器版解压后先运行 `初始化服务器.ps1`，再运行 `启动服务器.ps1`。所有数据、输出、备份和日志默认保存在交付文件夹中，也可在 `server-config.json` 中把备份目录改到其他磁盘或 NAS 映射路径。服务器版使用浏览器基础登录保护，仅建议部署在可信内网；公网访问需要另行配置 HTTPS 反向代理或 VPN。

## 隐私与数据

项目只保留脱敏模板。真实公司资料、会议草稿、AI 附件和输出文件由运行中的程序保存在用户数据目录或便携版的 `data`、`output` 中，不应提交到源码仓库或打入分享 ZIP。
