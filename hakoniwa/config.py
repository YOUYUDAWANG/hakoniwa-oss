"""配置从环境变量（HAKONIWA_ 前缀）或 .env 读。密钥类用 SecretStr，打印时不露。

默认值都是中性的：地址、路径空着就是没接，那一块功能关着。自己的实例把个人的值写在服务器的 .env 里。
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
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
    allowed_hosts: str = "127.0.0.1:8890,localhost:8890"  # MCP 的 Host 白名单，防 DNS 重绑定；放到公网时加上自己的域名
    # 时区：代码里还有几十处直接写了 Asia/Tokyo，统一改成读这一项之前，默认值先不动，免得日界线前后不一致
    timezone: str = "Asia/Tokyo"
    log_level: str = "INFO"

    @property
    def dsn(self) -> str:
        return self.database_url.get_secret_value()

    # 登录：网页用通行密钥（WebAuthn），agent 和脚本用 hk_ 开头的 key。
    rp_id: str = "localhost"   # 通行密钥绑定的域名，换域名旧密钥就不能用了，每台设备要重新登记
    origin: str = "http://localhost:8890"
    rp_since: str = ""   # 换到现在这个 rp_id 的时刻：早于它登记的通行密钥绑的是旧域名，已经用不了（设置里标出来）。空着不标
    # iOS / Mac 客户端的 Apple Team 和包名，写进关联域名文件（/.well-known/apple-app-site-association）。Team 空着不发这个文件
    ios_team_id: str = ""
    ios_bundle_id: str = ""
    mac_bundle_id: str = ""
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
    dev_owner: bool = False               # 只在本机开发时打开：来自 127.0.0.1 的请求当本人
    owner_name: str = ""                  # 提示词里怎么称呼主人；空着就说「用户」
    assistant_name: str = "箱庭助手"       # 默认助手显示名，可通过环境变量或设置自定义

    # 常驻大脑的远程屏幕接口（可选）。地址空着就不接
    nijika_screen_url: str = ""                       # 比如 ws://127.0.0.1:19119
    nijika_screen_token: SecretStr = SecretStr("")    # 远程常驻代理的会话令牌

    # 年轮（共享记忆，可选）：只经它的 HTTP 读接口和 MCP 工具。地址空着就是没接
    nenrin_url: str = ""
    nenrin_key: SecretStr = SecretStr("")

    # agent-autoloop 中台（可选）：箱庭作为卡片通道和事件源。地址空着就不启动
    loop_url: str = ""
    loop_source_key: SecretStr = SecretStr("")
    loop_channel_key: SecretStr = SecretStr("")
    loop_answerer: str = ""               # 在网页上回答中台卡片时报的名字；空着用 owner_name，再空用 owner
    watch_interval_seconds: float = 600.0
    # 收信和盯梢由 systemd timer 调命令行跑（hakoniwa mail sync / hakoniwa watch once），一个崩不连累另一个。
    # 没有 systemd 的环境（本机开发）把这个打开，主进程里照旧跑循环。
    background_loops: bool = False
    watch_fails_to_alert: int = Field(default=2, ge=1)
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
    # Safari 内核放 Ogg 时长会估错，Ogg 的歌换成 WebM 给它，换好的存在这里
    music_webm_cache_dir: str = "~/.hakoniwa/music-webm"
    music_webm_cache_max_mb: int = 8192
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

    # 封存列（人、健康、日记的自由文字）的加密密钥：32 字节 base64。丢了就读不回来
    seal_key: SecretStr = SecretStr("")

    # 思考层：同机只监听 127.0.0.1 的 Hindsight（见 insight.py）。空着就整个关掉
    insight_url: str = ""
    insight_bank: str = "hakoniwa"
    insight_env_file: str = ""   # Hindsight 容器的 env 文件路径；配置后保存模型设置时自动同步并重载，不留独立副本

    # 事件进料口与推送：年轮变更流的轮询间隔；Web Push 的 VAPID 密钥（`hakoniwa push vapid` 生成）。公钥或 subject 空着就不推手机
    events_poll_seconds: float = Field(default=60.0, ge=5.0)
    nenrin_client_name: str = "hakoniwa"   # 箱庭在年轮里的客户端名：变更流里自己写的事实不再绕回来
    vapid_private_key: SecretStr = SecretStr("")
    vapid_public_key: str = ""
    vapid_subject: str = ""               # mailto:你的邮箱 或 https://你的域名
    # GitHub webhook：POST /api/connectors/github 用这把密钥验 X-Hub-Signature-256；github_login 是本人的账号，自己的操作只记流水不打扰
    github_webhook_secret: SecretStr = SecretStr("")
    github_login: str = ""
    # 饭耳 FanEar 的 Webhook：POST /api/connectors/fanear 用这把密钥验，只能往进料口写，读不了任何东西
    fanear_webhook_secret: SecretStr = SecretStr("")
    voice_model_dir: str = "~/.hakoniwa/voice-models"   # 声纹和人声检测的模型文件放哪（第一次用时下载并校验）
    asr_url: str = ""                                   # 自建转写服务的地址；空着时不主动从网盘拉录音转写
    asr_key: SecretStr = SecretStr("")                  # 自建转写服务的 Bearer 密钥
    gallery_cache_dir: str = "~/.hakoniwa/gallery-cache"   # 看图从谷歌相册取过的图存一份（单张现取要 0.6–1 秒）
    gallery_cache_max_mb: int = 2048
    blob_dir: str = "~/.hakoniwa/blobs"                    # 阶段 4.3：加密大对象磁盘存储目录（代码目录之外）
    cover_cache_dir: str = "~/.hakoniwa/cover-cache"       # 阶段 4.3：音乐封面磁盘缓存目录（不加密、不备份）
    hermes_backup_dir: str = "backups/hermes"              # 家里 agent_host_15 助手会话库每日加密备份存放目录（相对服务工作目录或绝对路径）

    db_pool_min: int = Field(default=1, ge=1)
    db_pool_max: int = Field(default=8, ge=1)


@lru_cache
def get_settings() -> Settings:
    return Settings()


def owner_name(settings: Settings | None = None) -> str:
    """提示词里怎么称呼主人。"""
    s = settings or get_settings()
    return (s.owner_name or "").strip() or "用户"
