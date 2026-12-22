# 部署手册

## M0　现状与变更范围

依据管理员回报，Ubuntu 22.04 x86_64，Docker 29.9.1，容器 astrbot 已运行约两周，镜像为 soulter/astrbot 的 latest 镜像代理版本，AstrBot 4.30.3、Python 3.12.15。宿主机 /root/astrbot/data 绑定至 /AstrBot/data。三个 qq_official WebSocket 实例启用，无 NapCat。磁盘 39.01 GB 已用 32.1%，内存已用 72%。以上为用户提供的快照，实际资源需安装前复查。

推荐只选择“瞬子instanton”对应的平台 ID。请在 WebUI 确认显示名和实例 ID 是否一致，勿直接套用名称。保留另外两个实例、提示词、现有插件及平台配置。插件只用现有数据卷，无新增监听端口、独立服务、Compose 修改或容器重启要求。

在已授权 Workbench 终端做只读核对。勿粘贴完整 inspect、环境变量、配置、日志和消息原文。不要拉取 latest 覆盖现网版本。

```sh
docker inspect --format '{{.Config.Image}} {{.Image}} {{.State.Status}}' astrbot
docker inspect --format '{{range .Mounts}}{{println .Source .Destination .RW}}{{end}}' astrbot
docker exec astrbot python -V
docker exec astrbot python -m pip show astrbot boto3 botocore aiohttp
docker exec astrbot python -m pip check
docker exec astrbot sh -c 'id; pwd; df -h /AstrBot/data; test -w /AstrBot/data && echo writable'
docker stats --no-stream astrbot
free -h
```

可选只读自检。在确认插件文件已经放置后运行 `docker exec -w /AstrBot astrbot python /AstrBot/data/plugins/astrbot_plugin_group_library/tools/preflight.py`，它只核对版本、源码接口名、磁盘与访问权限，退出码 1 表示需检查。不会连接 QQ 或 R2，也不读取机器人配置。

源码镜像可能没有 astrbot 的 pip 元数据，版本以控制台核对。确认 Compose 项目、运行用户、实际插件目录、备份位置、命令冲突和插件自动更新策略。先用现有安全备份流程保存数据、配置与版本记录，限制备份读取权限。不要把含密钥的备份发到群或仓库。

## 安装与兼容性

1. 先在同镜像的隔离副本执行依赖预检。解压发行包后，在插件目录运行 `python -m pip install --dry-run -r requirements.txt`，检查解析计划。联网可能访问包源。仅在确认无冲突的维护窗口安装。若将替换 AstrBot 或其他插件依赖，暂停并根据实际环境锁定兼容版本，不强装、不全局升级。镜像重建后需复查依赖。
2. 在控制台插件管理中使用本地 ZIP 安装，若该版本关闭上传，可将解压后的单层 astrbot_plugin_group_library 目录放在宿主机 /root/astrbot/data/plugins/ 下，确保目录不存在再复制。用 AstrBot 自身插件安装机制处理 requirements.txt。手工放置时若缺包，先确认对同一容器解释器的影响，经批准再执行 `docker exec astrbot python -m pip install -r /AstrBot/data/plugins/astrbot_plugin_group_library/requirements.txt`。随后 pip check，只加载本插件。系统 Python 不需要安装任何包。
3. 默认关闭，先检查其它机器人是否仍响应。指令名“资料”由 AstrBot 全局注册，若已有同名指令应先解决冲突。仅平台 ID、类型和群白名单匹配后插件才处理请求。在 WebUI 中按下表填写，保存后按版本要求仅重载本插件。
4. 第一个匹配的指令会初始化数据库和单 worker，重启后可用 `/资料 健康` 唤起恢复。先在测试群试帮助与权限，再配置 R2。无 R2 时健康显示 R2_CONFIG，检索可用，禁止入库与签名。首次核对可能显示 CHECKING，请稍候复查。
5. 容器路径以 StarTools.get_data_dir 返回值为准。默认数据目录 D 为 /AstrBot/data/plugin_data/astrbot_plugin_group_library，宿主机对应 /root/astrbot/data/plugin_data/astrbot_plugin_group_library。必须使用本地持久盘和同一实例。D 和 temp 权限 0700，凭据 0600。数据库、暂存及凭据不能放入插件代码目录。专用目录不得是符号链接。

## 配置面板

[完整默认值](../config.example.json) 和 [面板定义](../_conf_schema.json) 同步维护。示例文件无需覆盖现网配置。所有 ID 都按字符串保存，列表逐项填写。不要将凭据填入面板。

| 参数 | 默认与设置 |
|---|---|
| enabled | false。先完成试点配置 |
| adapter、platform_id | qq_official，实例 ID 默认空，必须精确填入。不要填应用密钥 |
| allowed_group_ids、admin_qq_ids | 均为空。官方模式分别填写 group_openid 与 member_openid，非群号、昵称或普通 QQ 号。通过受限管理员控制台核对该实例收到的试点群事件和发送者身份，不把事件 JSON 发到聊天。无法核实时保持关闭 |
| c2c_bindings | 默认空。私聊事件使用 user_openid。默认要求两端 ID 字符串完全相同。若不同，只能由管理员独立核实同一人后填写一对一的 `成员OpenID=私聊OpenID`。先用自有无敏感信息文件验证实际收件人。无可信映射时禁止发放 |
| bot_qq_id、allow_group_admin、allow_self_archive | 仅 aiocqhttp 后端。指定机器人 QQ 号，群管理员继承和自助归档均默认关闭。官方模式固定仅配置管理员可归档 |
| bucket、source_hosts | 桶名默认空。引用下载只允许逐个核实的精确小写域名，HTTPS 443、公共 IPv4。不要填 URL、端口、星号或 IP。需从管理员自有测试附件核实首跳及所有跳转域名。初期留空即可走受控目录 |
| inbox_enabled | false。开启后仅管理员可列出并导入 D/inbox/群OpenID/ 的直接子文件 |
| storage_quota_bytes、group_quota_bytes | 各 100000000000，可下调。总容量含所有群、未核对对象、预留及已下架对象 |
| max_file_bytes、per_user_daily_bytes | 单文件 536870912，个人每日新增 1073741824，按上海日期，单文件配置硬上限 4 GiB。建议在当前主机先降至 16 MiB 试点 |
| min_free_disk_bytes | 2147483648，暂存后仍须保留。手工投放另占空间 |
| download_ttl_seconds、source_download_timeout | 签名 300 秒，最高 900 秒。源下载总超时 600 秒 |
| max_pending、max_attempts、search_page_size | 50 个任务含运行中，最多尝试 3 次，每页 10 条，最多 50。固定并发 1 |
| allowed_extensions、require_scan | 内置允许列表只可缩减。要求杀毒扫描时当前版本拒绝新归档。默认只做基础类型检查 |

## 私有 R2 与费用

尚未开通时无需购买即可本地测试。管理员明确接受费用后，在 Cloudflare 创建专用私有 Standard 桶，关闭 r2.dev 和公开域名，不与其他程序共写。仅给此桶 Object Read & Write 权限，禁止账号级管理令牌。核实 S3 endpoint 与 DNS、TLS、跨境链路。在 ECS 上测试无凭据连通性可用 `curl -sS -o /dev/null -w '%{http_code}\n' --connect-timeout 8 "https://实际账户ID.r2.cloudflarestorage.com"`。返回拒绝访问仅说明 HTTPS 可达。请勿禁用 TLS 检查。

复用已有挂载时，确认路径与容器用户后，在受信任的交互终端输入下列命令。终端会隐藏输入，脚本拒绝覆盖文件。若堡垒机记录键盘输入，请改用受保护的秘密管理渠道。

```sh
docker exec -it astrbot python /AstrBot/data/plugins/astrbot_plugin_group_library/tools/configure_r2.py
```

按提示填写 S3 endpoint、Access Key ID 和 Secret Access Key。endpoint 形如 `https://<32位账户ID>.r2.cloudflarestorage.com`，不要带尾部斜线。配置写到 D/r2.private.json。若已有安全环境注入方式，可改用 [.env.example](../.env.example) 中三个变量。任一环境变量非空即选择环境方式，不能混搭。插件不会自动加载 .env。密钥轮换需保管旧文件，替换后仅重载插件，验收通过后由管理员撤销旧令牌。同容器同 UID 的代码可能访问这些秘密，生产只安装可信插件。若需要修改 Compose，先展示差异并取得确认。

100 GB 为业务上限。免费额度、存储单价、读写请求、备份和 ECS 流量单独核算，启用前查看 [Cloudflare 当前定价](https://developers.cloudflare.com/r2/pricing/) 和账单，配置告警。归档经过 QQ → ECS → R2 并由 ECS 完整回读校验，成员下载直连 R2。每小时核对一次清单，达到 80% 和 95% 写管理员日志及健康提示。账单告警不阻止扣费。

## 试点与故障处理

- 管理员在试点群回复包含一份自有文件的消息并发送归档指令。官方引用需要 103 消息、引用 ID、附件名及可信 HTTPS URL。无大小时预留单文件上限并要求 Content-Length。无此结构则使用下一项。平台可能限制文件类型、外链和 C2C，无法保证成功。
- 开启 inbox_enabled 后，在 D/inbox 下按实际群 OpenID 建独立目录，仅允许受信任的管理员及容器用户写入。目录权限 0700，文件 0600，属主与运行用户一致。将已授权文件放入该目录，不嵌套，不链接。群内发待导入查看候选，再逐个导入。候选名称会在本群显示。插件不清理投放文件，核验完请按自己的保留规则管理。
- 官方模式先私聊发送接收，再立即在群里请求下载。若出现 PRIVATE_REQUIRED 对应提示，确认私聊已开启、实例相同、ID 绑定正确。平台拒收外链时请核查平台许可及域名策略，不绕过限制，禁止改成群发。禁开 SDK 调试日志，检查上游日志、代理、群历史和其他插件的保留行为。
- REPLY_REQUIRED 或 REPLY_AGAIN 表示需重新引用或手工投放。URL_DENIED 请核对域名及公网解析。TYPE_DENIED、BAD_NAME、SIZE_MISMATCH 请检查文件类型、文件名、传输大小。DISK_LOW 暂停投放并检查宿主盘。QUOTA_EXCEEDED、DAILY_LIMIT、QUEUE_FULL 请查容量和队列。INTEGRITY_MISMATCH、OBJECT_MISSING、BUCKET_CHANGED 立即暂停导入并按对账流程处理，不要直接改表。R2_CONFIG 检查配置来源、文件权限与依赖，R2_DENIED 检查授权，R2_UNAVAILABLE 检查网络、端点和服务状态。
- 启用前关闭现有系统中对试点文件的自动解析或转发，若涉及其他插件必须先单独确认。此插件不调用大模型，不能控制其他程序。

## 升级、回滚和停用

先停止提交，检查状态并等待运行任务完成，取消仍在等待的任务或保留恢复。备份数据库和配置，记录已验证的发行包、依赖快照及镜像 digest。停用本插件后再换包，避免多个进程同时打开目录。新版本首次初始化在事务内应用编号迁移。回滚时先停用，恢复原代码和兼容依赖，若数据库版本不兼容，按隔离恢复流程操作。复测三个实例与原有插件。

卸载前单独备份 D 和插件配置，确认控制台卸载选项不会同时清除持久数据。优先仅停用插件。禁止自动卸载共享 Python 包、覆盖其他插件配置或删除 R2、QQ、数据库和备份。已发出的链接可能在过期前继续有效。
