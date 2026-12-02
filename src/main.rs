//! Weekend Radar —— Rust 原生唯一入口。

use clap::{ArgGroup, Parser};
use std::path::PathBuf;
use std::process;

use weekend_radar::core::config::{apply_env_and_city, load_config, CliOverrides};
use weekend_radar::core::fetch::default_log;
use weekend_radar::mcp::run_mcp_stdio;
use weekend_radar::pipeline::{do_install_cron, do_plan, do_probe, do_run, do_weekend_digest};
use weekend_radar::selftest::run_self_test;
use weekend_radar::server::do_serve;

#[derive(Parser, Debug)]
#[command(
    name = "weekend-radar",
    about = "周末活动雷达 —— 多城市抓取 / LLM 提取 / SQLite 差分 / 多渠道 Webhook 推送"
)]
#[command(group(
    ArgGroup::new("mode")
        .args(["plan", "probe", "self_test", "run", "weekend_digest", "serve", "install_cron", "mcp"])
))]
struct Cli {
    /// 只读：抓取+提取+打印，不写库不推送（默认）
    #[arg(long)]
    plan: bool,

    /// 逐源健康探测 + LLM 协议探测
    #[arg(long)]
    probe: bool,

    /// 离线自测，不联网
    #[arg(long = "self-test")]
    self_test: bool,

    /// 正式运行：入库存档+写报告+按需推送
    #[arg(long)]
    run: bool,

    /// 推送「本周末去哪儿」精选速览（聚焦本周末 + 天气建议 + 临近截止）
    #[arg(long = "weekend-digest")]
    weekend_digest: bool,

    /// 启动 Web 服务控制台
    #[arg(long)]
    serve: bool,

    /// 把每日 09:00 的定时任务写入 crontab（幂等）
    #[arg(long = "install-cron")]
    install_cron: bool,

    /// 启动零依赖 MCP Server（JSON-RPC 2.0 over stdio）
    #[arg(long)]
    mcp: bool,

    /// 配合 --serve：Web 服务端口（默认 8000）
    #[arg(long, default_value_t = 8000)]
    port: u16,

    /// 配合 --serve：绑定主机（默认 127.0.0.1，仅本机可访问）
    #[arg(long, default_value = "127.0.0.1")]
    host: String,

    /// 配合 --run / --weekend-digest：全流程但不推送
    #[arg(long = "dry-run")]
    dry_run: bool,

    /// 配合 --weekend-digest：推送前先抓取刷新一次库内数据
    #[arg(long)]
    refresh: bool,

    /// 配合 --run：强制触发推送（忽略无实质变化与条数门槛）
    #[arg(long = "force-push")]
    force_push: bool,

    /// 指定配置文件路径（默认 config.ini）
    #[arg(long)]
    config: Option<PathBuf>,

    /// 覆盖目标城市（如：北京、上海、广州、深圳、杭州、成都）
    #[arg(long)]
    city: Option<String>,

    /// 覆盖 AI Provider
    #[arg(long)]
    provider: Option<String>,

    /// 覆盖 LLM 模型名
    #[arg(long)]
    model: Option<String>,

    /// 覆盖 LLM 接口地址
    #[arg(long = "base-url")]
    base_url: Option<String>,

    /// 覆盖推送渠道，支持逗号分隔
    #[arg(long)]
    channel: Option<String>,
}

#[tokio::main]
async fn main() {
    let cli = Cli::parse();
    let log = default_log();

    let code = if cli.self_test {
        run_self_test(&log).await
    } else if cli.install_cron {
        do_install_cron("0 9 * * *", &log)
    } else if cli.mcp {
        run_mcp_stdio().await;
        0
    } else if cli.serve {
        do_serve(&cli.host, cli.port).await
    } else {
        let mut cfg = load_config(cli.config.as_deref());
        let ov = CliOverrides {
            city: cli.city,
            provider: cli.provider,
            model: cli.model,
            base_url: cli.base_url,
            channel: cli.channel,
        };
        apply_env_and_city(&mut cfg, Some(&ov));

        if cli.probe {
            do_probe(&cfg, &log).await
        } else if cli.run {
            do_run(&cfg, cli.dry_run, cli.force_push, &log, None).await
        } else if cli.weekend_digest {
            do_weekend_digest(&cfg, cli.dry_run, cli.refresh, &log, None).await
        } else {
            do_plan(&cfg, &log).await
        }
    };

    if code != 0 {
        process::exit(code);
    }
}
