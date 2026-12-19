"""配置从环境变量（HAKONIWA_ 前缀）或 .env 读。密钥类用 SecretStr，打印时不露。

默认值都是中性的：地址、路径空着就是没接，那一块功能关着。自己的实例把个人的值写在服务器的 .env 里。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Machine(BaseModel):
    """一台要看占用、做清点的机器。ssh 是 ssh 配置里的主机名，空着表示就是跑采集的这台。"""

    id: str
    platform: Literal["linux", "macos", "windows"]
    ssh: str | None = None
    label: str = ""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HAKONIWA_", env_file=".env", extra="ignore")

    database_url: SecretStr = SecretStr("postgresql://hakoniwa@127.0.0.1:5432/hakoniwa")
    host: str = "127.0.0.1"
    port: int = 8890
    allowed_hosts: str = "127.0.0.1:8890,localhost:8890,127.0.0.1:18890,localhost:18890"  # MCP 的 Host 白名单（含本机与 WSL 隧道回环），放到公网时加上自己的域名
    # 时区：代码里还有几十处直接写了 Asia/Tokyo，统一改成读这一项之前，默认值先不动，免得日界线前后不一致
    timezone: str = "Asia/Tokyo"
    log_level: str = "INFO"

    @property
    def dsn(self) -> str:
        return self.database_url.get_secret_value()

    # 登录：网页用通行密钥（WebAuthn），agent 和脚本用 hk_ 开头的 key。
    rp_id: str = "localhost"   # 通行密钥绑定的域名，换域名旧密钥就不能用了，每台设备要重新登记
    origin: str = "http://localhost:8890"
    external_collab_key_ids: tuple[int, ...] = ()  # 为空默认关闭；只接受经核对的两把 key 的后台编号
    collab_letter_key_ids: tuple[int, ...] = ()  # 为空默认关闭。只填已核对的 grokbot 钥匙编号，编号不进仓库
    trusted_local_key_ids: tuple[int, ...] = ()  # 为空默认关闭；只填已核对的本机主力工具钥匙编号（不进仓库），其留话交接按受信任本机委托放行
    relayed_consent_key_ids: tuple[int, ...] = ()  # 为空默认关闭；不按名字白名单认，只接受锁定的转达方访问钥匙编号（不进仓库，ref）
    rp_since: str = ""   # 换到现在这个 rp_id 的时刻：早于它登记的通行密钥绑的是旧域名，已经用不了（设置里标出来）。空着不标
    # iOS / Mac 客户端的 Apple Team 和包名，写进关联域名文件（/.well-known/apple-app-site-association）。Team 空着不发这个文件
    ios_team_id: str = ""
    ios_bundle_id: str = ""
    ios_music_bundle_id: str = ""
    ios_books_bundle_id: str = ""
    mac_books_bundle_id: str = ""
    mac_bundle_id: str = ""
    mac_cinema_bundle_id: str = ""
    mac_gallery_bundle_id: str = ""
    mac_mail_bundle_id: str = ""
    legacy_hosts: str = ""   # 改名前的域名，逗号分隔：网页跳到 origin；接口、MCP、健康检查照常（老配置不断）
    session_days: int = 30
    # 给只认标准 OAuth 的客户端用。回调只放行这些 https 域名，空着就是关；谁能授权仍由本人的通行密钥登录决定
    oauth_redirect_hosts: str = ""
    oauth_access_ttl_seconds: int = 3600
    oauth_refresh_ttl_days: int = 30
    # 也认 Cloudflare Access 的 JWT（配了 team 和 AUD 才生效）
    access_team_domain: str = ""          # 比如 xxx.cloudflareaccess.com
    access_aud: str = ""                  # Access 应用的 AUD 标签
    owner_emails: str = ""                # 逗号分隔，能以本人身份登录的邮箱
    # 通用 OIDC 单点登录（对接 Pocket ID 等统一通行密钥源；不填即关闭，保留原有网页通行密钥）
    oidc_issuer: str = ""
    oidc_client_id: str = ""
    oidc_client_secret: SecretStr = SecretStr("")
    oidc_allowed_subs: str = ""           # 逗号分隔，允许以本人身份登录的 OIDC subject（优先于邮箱校验）

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_issuer.strip() and self.oidc_client_id.strip() and self.oidc_client_secret.get_secret_value().strip())
    persona_preview_enabled: bool = False  # 仅完成部署验收的本人文字角色入口启用
    persona_clock_card_id: str = ""  # 本人批准的单张角色卡。默认所有次角色无工具。
    dev_owner: bool = False               # 只在本机开发时打开：来自 127.0.0.1 的请求当本人
    owner_name: str = ""                  # 提示词里怎么称呼主人；空着就说「用户」
    assistant_name: str = "箱庭助手"      # 助手默认称呼（可在环境变量 HAKONIWA_ASSISTANT_NAME 自定义）

    # 家里 WSL 常驻 T3 工作台网关，经专用隧道到本机（t3_workspace.py）。地址空着就不接
    workshop_kettu_enabled: bool = False
    t3_url: str = ""                                  # 比如 http://127.0.0.1:19773
    t3_token: SecretStr = SecretStr("")               # 本机与 WSL t3_gateway 共用的鉴权令牌

    # 年轮（共享记忆）：只经它的 HTTP 读接口和 MCP 工具，不碰它的库。地址空着就是没接
    nenrin_url: str = ""
    nenrin_key: SecretStr = SecretStr("")

    # QQ 群里本人说的话：只读一份 QQ 机器人存的聊天记录（journal.sqlite3），只收本人在这几个群里的发言。路径空着就不采
    qq_journal: str = ""
    qq_owner: str = ""                    # 本人的 QQ 号
    qq_scopes: str = ""                   # 逗号分隔，messages.scope 的原值，比如 qq-napcat:GroupMessage:123

    # agent-autoloop 中台：箱庭是它的卡片通道和事件源。地址空着就都不启动
    loop_url: str = ""
    loop_source_key: SecretStr = SecretStr("")
    loop_channel_key: SecretStr = SecretStr("")
    loop_answerer: str = ""               # 在网页上回答中台卡片时报的名字；空着用 owner_name，再空用 owner
    watch_interval_seconds: float = 600.0
    # 收信和盯梢由 systemd timer 调命令行跑（hakoniwa mail sync / hakoniwa watch once），一个崩不连累另一个。
    # 没有 systemd 的环境（本机开发）把这个打开，主进程里照旧跑循环。
    background_loops: bool = False
    watch_fails_to_alert: int = Field(default=2, ge=1)
    # 精确主机静音列表（逗号或空白分隔）：仅停这些精确主机的掉线提醒，保留同实体私网地址、同根域其它主机、资源展示与探活接口；设空即可恢复。
    watch_quiet_hosts: str = ""
    renew_thresholds: str = "30,7,1,0"

    # 要看占用、做清点的机器（JSON 列表，每项 {"id", "platform": linux|macos|windows, "ssh", "label"}）。空着就一台都不看
    machines: list[Machine] = []
    # 除了本机家目录下的 .agent-autoloop/worktrees，派活交回来的工作副本还可以在哪些根目录下（别的机器上的），逗号分隔
    worktree_roots: str = ""

    # 机器实时占用：读 Beszel 中枢的库（库归 root 时打开 beszel_sudo，用 sudo 只读打开）。路径空着就不显示
    beszel_db: str = ""
    beszel_sudo: bool = False
    beszel_systems: str = ""  # 只看这几台：Beszel 里的机器名，逗号分隔；空着就全看

    # 音乐库（Navidrome）的内部直连：同一台机器上读 Navidrome 库里的签名密钥，给 navidrome_user 签短期 JWT，用户不用填密码。
    # 路径空着或库不存在（本机开发）就回到「在应用里填账号」。
    navidrome_db: str = ""
    navidrome_user: str = ""            # 空着：库里第一个管理员
    navidrome_encryption_key: SecretStr = SecretStr("")   # Navidrome 的 ND_PASSWORDENCRYPTIONKEY；没配就是它的默认值
    # 库外带歌：另一台机器上的音乐入库服务（在线适配），经 SOCKS 代理连过去。密钥文件不存在时这个功能就是关的
    music_online_url: str = ""
    music_online_proxy: str = ""        # 也给读 MV 字幕用；空着直连
    music_online_key_file: str = ""
    # 可选私有歌词网关；没填时走网易云 + LRCLIB 多源解析
    music_lyrics_url: str = ""
    music_lyrics_token: SecretStr = SecretStr("")
    # Safari WebM 沿用原目录，音栖 MP4 版本放在 apple/、saver/ 子目录
    music_webm_cache_dir: str = "~/.hakoniwa/music-webm"
    music_webm_cache_max_mb: int = 8192
    music_indexed_cache_max_mb: int = 4096
    music_apple_cache_max_mb: int = 4096
    music_saver_cache_max_mb: int = 20480
    # 第二个歌词网关：LDDC 逐字歌词聚合服务（QQ、酷狗、网易的逐字时间和译文），同一种协议。和上面的网关、网易、LRCLIB 一起查，择优
    music_lddc_url: str = ""
    music_lddc_token: SecretStr = SecretStr("")

    # 放映厅：接 Emby。箱庭在 Emby 里有自己的一把 API key，存在只有服务用户能读的文件里；地址或文件空着就是关的。
    # emby_user 空着：最近活跃的那个 Emby 用户，进度和电视、播放器上的是同一份。
    # emby_public_hosts：片子跳转链上属于自己的域名，服务端会跟着它走，直到拿到片源的地址。
    emby_url: str = ""
    emby_key_file: str = ""
    emby_user: str = ""
    emby_public_hosts: str = ""
    emby_staging_dir: str = ""
    # 点播找片：经受限入口（ssh 别名，指向 hakoniwa-ingest 的 cinema-media 动作）跑容器里的找片脚本。空着这个功能就是关的
    cinema_media_ssh: str = ""
    cinema_media_timeout: float = 110.0

    # 封存列（人、健康、日记的自由文字）的加密密钥：32 字节 base64。丢了就读不回来
    seal_key: SecretStr = SecretStr("")

    # 思考层后端：hindsight（旧独立容器）| shadow（双跑盲测）| native（箱庭原生 pgvector + 周综合，退役 Hindsight）
    insight_backend: str = "hindsight"
    embed_url: str = ""  # 复用家里显卡 TEI 向量接口（与年轮同源，空则降级原文检索）
    # 旧思考层：同机只监听 127.0.0.1 的 Hindsight（见 insight.py）。native 模式下不再依赖
    insight_url: str = ""
    insight_bank: str = "hakoniwa"
    insight_env_file: str = ""   # Hindsight 容器的 env 文件路径；配置后保存模型设置时自动同步并重载，不留独立副本

    # 事件进料口与推送：年轮变更流的轮询间隔；Web Push 的 VAPID 密钥（`hakoniwa push vapid` 生成）。公钥或 subject 空着就不推手机
    events_poll_seconds: float = Field(default=60.0, ge=5.0)
    nenrin_client_name: str = "hakoniwa"   # 箱庭在年轮里的客户端名：变更流里自己写的事实不再绕回来
    vapid_private_key: SecretStr = SecretStr("")
    vapid_public_key: str = ""
    vapid_subject: str = ""               # mailto:你的邮箱 或 https://你的域名
    # Apple APNs（付费开发者账号 .p8 推送密钥：仅存服务器 .env 或 chmod 600 文件，不入库；空着时关闭原生推送）
    apns_team_id: str = ""
    apns_key_id: str = ""
    apns_bundle_id: str = ""
    apns_key_path: str = ""
    apns_key_pem: SecretStr = SecretStr("")
    apns_use_sandbox: bool = False
    # GitHub webhook：POST /api/connectors/github 用这把密钥验 X-Hub-Signature-256；github_login 是本人的账号，自己的操作只记流水不打扰
    github_webhook_secret: SecretStr = SecretStr("")
    github_login: str = ""
    # 饭耳 FanEar 的 Webhook：POST /api/connectors/fanear 用这把密钥验，只能往进料口写，读不了任何东西
    fanear_webhook_secret: SecretStr = SecretStr("")
    voice_model_dir: str = "~/.hakoniwa/voice-models"   # 声纹和人声检测的模型文件放哪（第一次用时下载并校验）
    asr_url: str = ""                                   # 自建转写服务的地址；空着时不主动从网盘拉录音转写
    asr_key: SecretStr = SecretStr("")                  # 自建转写服务的 Bearer 密钥
    rag_embed_url: str = ""                             # 多语言语义检索向量服务地址；空着时走 L0 本地词法
    rag_embed_model: str = "Qwen/Qwen3-Embedding-0.6B"  # 多语言向量模型名（按 model 列与 ::shared 隔离派生缓存）
    rag_rerank_url: str = ""                            # 可选轻量重排服务地址；空着时跳过精排
    rag_api_key: SecretStr = SecretStr("")              # 多语言向量与重排服务的 Bearer 密钥
    rag_api_key_file: str = ""                          # 同机只读密钥文件路径（不入库、不硬编码）
    rag_strategy: str = "tiered"                        # 检索策略：tiered | lexical_l0 | lexical_legacy | semantic_only | hybrid_rrf | hybrid_rerank
    cognition_compaction_v2: str = "1"                  # 0 关闭 C1 分句剥离与滚雪球；WSL 读同名环境变量
    cognition_retrieval_v2: str = "1"                   # 0 关闭 C2，回退现役词法，且不向外发向量/重排请求
    cognition_recent_block: str = "0"                   # 0 关闭；1 只开本人、有线程号、且非主线程的回合；或逗号分隔的线程号白名单
    rag_query_timeout: float = Field(default=1.5, ge=0.1)     # 在线短超时（秒）。连接拒绝约十毫秒退回；端点挂起等到这个上限再熔断
    rag_cooldown_seconds: float = Field(default=10.0, ge=0.0) # 熔断后的冷却秒数。冷却期内不再探测远端，直接退回本地词法
    gallery_cache_dir: str = "~/.hakoniwa/gallery-cache"   # 看图与画桌从谷歌相册取过的图存一份，默认 10GB 避免频繁驱逐回源
    gallery_cache_max_mb: int = 10240
    blob_dir: str = "~/.hakoniwa/blobs"                    # 阶段 4.3：加密大对象磁盘存储目录（代码目录之外）
    mcp_tool_output_offload_enabled: bool = True           # MCP 大工具输出外置总开关（false 时新返回透传内联，不影响已有归档复读）
    cover_cache_dir: str = "~/.hakoniwa/cover-cache"       # 阶段 4.3：音乐封面磁盘缓存目录（不加密、不备份）
    hermes_backup_dir: str = "backups/hermes"              # 家里 WSL 虹夏会话库每日加密备份存放目录（相对服务工作目录或绝对路径）
    # 电子书（Z-Library & 微信读书，heartleo/zlib CLI 薄封装）：zlib_bin 空时自动查 ~/.local/bin/zlib 与 PATH
    zlib_bin: str = ""
    zlib_home_dir: str = ""                                # 空时沿用服务用户的 HOME（~/.config/zlib），测试可指定隔离目录
    books_dir: str = "~/.hakoniwa/books"                   # 已下载电子书的本地落盘目录
    reading_dicts_dir: str = "~/.hakoniwa/dicts"           # 跨语言离线词典 SQLite 目录（Tomoshi/JMdict + ECDICT + CC-CEDICT）
    # Books 独立服务拆仓接缝（Step 5.1 PR 3）：默认空 URL + 核心挂载 True，现网行为 100% 零变化
    books_internal_url: str = ""                           # 独立 Books 服务内部地址（非空时实时陪读与 MCP 走 HTTP 边界）
    books_internal_token: str = ""                         # 核心与独立 Books 服务共用的内部鉴权令牌（X-Hakoniwa-Internal-Token）
    mount_books_in_core: bool = True                       # False 时核心 server.py 不再挂载 /api/books/*，交由独立 books_app 承接
    # Cinema 独立服务拆仓接缝（Step 5.2 PR 3）：默认空 URL + 核心挂载 True，现网行为 100% 零变化
    cinema_internal_url: str = ""                          # 独立 Cinema 服务内部地址（非空时实时查片/MCP/整理/例行/探索走 HTTP 边界）
    cinema_internal_token: str = ""                        # 核心与独立 Cinema 服务共用的内部鉴权令牌（X-Hakoniwa-Internal-Token）
    mount_cinema_in_core: bool = True                      # False 时核心 server.py 不再挂载 /api/cinema/*，交由独立 cinema_app 承接
    # Music 独立服务拆仓接缝（Step 5.3 PR 3）：默认空 URL + 核心挂载 True，现网行为 100% 零变化
    music_internal_url: str = ""                           # 独立 Music 服务内部地址（非空时实时播控/上下文/MCP/例行走 HTTP 边界）
    music_internal_token: str = ""                         # 核心与独立 Music 服务共用的内部鉴权令牌（X-Hakoniwa-Internal-Token）
    mount_music_in_core: bool = True                       # False 时核心 server.py 不再挂载 /api/music/* 与曲绘续画，交由独立 music_app 承接
    # Gallery 独立服务拆仓接缝（Step 5.4 PR 2）：默认空 URL + 核心挂载 True，现网行为 100% 零变化
    gallery_internal_url: str = ""                         # 独立 Gallery 服务内部地址（非空时画桌/曲绘/画作对 GPhotos 介质存取走 HTTP 边界）
    gallery_internal_token: str = ""                       # 核心与独立 Gallery 服务共用的内部鉴权令牌（X-Hakoniwa-Internal-Token）
    mount_gallery_in_core: bool = True                     # False 时核心 server.py 不再挂载 /api/gallery/* 与 /api/connect/gphotos*，交由独立 gallery_app 承接
    # Mail 独立服务拆仓接缝（Step 5.5 PR 4）：默认空 URL + 核心挂载 True，现网行为 100% 零变化
    mail_internal_url: str = ""                            # 独立 Mail 服务内部地址（非空时邮箱 MCP/拍板卡/投影/线索同步走 HTTP 边界）
    mail_internal_token: str = ""                          # 核心与独立 Mail 服务共用的内部鉴权令牌（X-Hakoniwa-Internal-Token）
    mount_mail_in_core: bool = True                        # False 时核心 server.py 不再挂载 /api/mail*、/api/mailbox* 与邮箱实时/定时循环，交由独立 mail_app 承接

    db_pool_min: int = Field(default=1, ge=1)
    db_pool_max: int = Field(default=20, ge=1)

    # 1A 切主前置安全护栏（Step 4A）：严格只读运行模式与持久化主节点代际号（primary_epoch）
    read_only_mode: bool = False          # True 时跳过迁移与全部后台写循环，写接口一律返回 503 read_only_mode
    node_role: str = "primary"            # primary | standby（默认 primary，保持现有生产行为零改变；非 primary 默认拒写）
    node_id: str = ""                     # 可选节点主权标识（如 node-a / node-b）；非空时必须与 cluster_epoch.owner_node 一致
    expected_epoch: int | None = None     # 显式锁定允许写入的 cluster_epoch 代际号；空则启动时自动认领当前库 epoch

    @field_validator("expected_epoch", mode="before")
    @classmethod
    def _empty_expected_epoch_to_none(cls, v: object) -> object:
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("node_role", mode="before")
    @classmethod
    def _normalize_node_role(cls, v: object) -> str:
        raw = str(v or "").strip().lower()
        return raw or "primary"

    @field_validator("node_id", mode="before")
    @classmethod
    def _normalize_node_id(cls, v: object) -> str:
        return str(v or "").strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()


def owner_name(settings: Settings | None = None) -> str:
    """提示词里怎么称呼主人。"""
    s = settings or get_settings()
    return (s.owner_name or "").strip() or "用户"
