//! Weekend Radar —— Rust 原生唯一入口。

use clap::{ArgGroup, Parser};
use std::path::PathBuf;
use std::process;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::Semaphore;
use tokio::task::JoinSet;

use weekend_radar::core::config::{
    apply_env_and_city, city_concurrency, load_config, normalize_city_name, resolve_city_list,
    CliOverrides,
};
use weekend_radar::core::fetch::{default_log, LogFn};
use weekend_radar::mcp::run_mcp_stdio;
use weekend_radar::pipeline::{
    do_install_cron, do_plan, do_probe, do_run, do_run_unlocked, do_weekend_digest,
    do_weekend_digest_unlocked, ProcessLockGuard, EXIT_FAIL,
};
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

    /// 覆盖目标城市（支持逗号分隔多城或 all，如：北京,上海,深圳）
    #[arg(long)]
    city: Option<String>,

    /// 覆盖允许推送的城市（逗号分隔，如：北京,深圳；填 none 表示仅入库不推送）
    #[arg(long = "push-cities")]
    push_cities: Option<String>,

    /// 覆盖多城市批量采集并发上限（1~6，默认读配置 city_concurrency=3）
    #[arg(long)]
    concurrency: Option<usize>,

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
        let base_cfg = load_config(cli.config.as_deref());
        let fallback_city = {
            let c = base_cfg.get("radar", "city");
            if c.is_empty() { "北京" } else { c }
        }
        .to_string();
        let raw_city_vec: Vec<String> = cli.city.clone().into_iter().collect();
        let target_cities = resolve_city_list(&raw_city_vec, &fallback_city);
        let cli_push_allow: Option<Vec<String>> = cli.push_cities.as_deref().and_then(|raw| {
            let trimmed = raw.trim();
            if trimmed.is_empty() {
                None
            } else if matches!(trimmed.to_lowercase().as_str(), "none" | "无" | "关闭") {
                Some(Vec::new())
            } else {
                Some(resolve_city_list(&[trimmed.to_string()], &fallback_city))
            }
        });

        if target_cities.len() <= 1 {
            let city_name = &target_cities[0];
            let mut cfg = base_cfg;
            let ov = CliOverrides {
                city: Some(city_name.clone()),
                provider: cli.provider,
                model: cli.model,
                base_url: cli.base_url,
                channel: cli.channel,
            };
            apply_env_and_city(&mut cfg, Some(&ov));

            let mut city_dry_run = cli.dry_run;
            if let Some(ref allow) = cli_push_allow {
                let norm_city = normalize_city_name(city_name);
                if allow.iter().any(|c| normalize_city_name(c) == norm_city) {
                    cfg.set("push", "push_cities", "");
                } else {
                    city_dry_run = true;
                }
            }

            if cli.probe {
                do_probe(&cfg, &log).await
            } else if cli.run {
                do_run(&cfg, city_dry_run, cli.force_push, &log, None).await
            } else if cli.weekend_digest {
                do_weekend_digest(&cfg, city_dry_run, cli.refresh, &log, None).await
            } else {
                do_plan(&cfg, &log).await
            }
        } else {
            let need_proc_lock = cli.run || (cli.weekend_digest && cli.refresh);
            let _proc_lock = if need_proc_lock {
                match ProcessLockGuard::acquire_default() {
                    Ok(g) => Some(g),
                    Err(msg) => {
                        log(&format!("[!] {msg}"));
                        process::exit(EXIT_FAIL);
                    }
                }
            } else {
                None
            };

            let max_conc = cli
                .concurrency
                .unwrap_or_else(|| city_concurrency(&base_cfg))
                .clamp(1, 6)
                .min(target_cities.len());
            log(&format!(
                "========== 开始并发处理 {} 座城市（并发上限 {max_conc}） ==========",
                target_cities.len()
            ));

            let sem = Arc::new(Semaphore::new(max_conc));
            let mut set = JoinSet::new();

            for (idx, city_name) in target_cities.iter().enumerate() {
                let sem_c = sem.clone();
                let mut cfg = base_cfg.clone();
                let ov = CliOverrides {
                    city: Some(city_name.clone()),
                    provider: cli.provider.clone(),
                    model: cli.model.clone(),
                    base_url: cli.base_url.clone(),
                    channel: cli.channel.clone(),
                };
                apply_env_and_city(&mut cfg, Some(&ov));

                let mut city_dry_run = cli.dry_run;
                if let Some(ref allow) = cli_push_allow {
                    let norm_city = normalize_city_name(city_name);
                    if allow.iter().any(|c| normalize_city_name(c) == norm_city) {
                        cfg.set("push", "push_cities", "");
                    } else {
                        city_dry_run = true;
                    }
                }

                let city_owned = city_name.clone();
                let base_log = log.clone();
                let stagger_ms = ((idx % max_conc) as u64) * 350;
                let run_flag = cli.run;
                let probe_flag = cli.probe;
                let digest_flag = cli.weekend_digest;
                let force_push = cli.force_push;
                let refresh = cli.refresh;

                set.spawn(async move {
                    let Ok(_permit) = sem_c.acquire_owned().await else {
                        return EXIT_FAIL;
                    };
                    if stagger_ms > 0 {
                        tokio::time::sleep(Duration::from_millis(stagger_ms)).await;
                    }
                    let tag = format!("[{city_owned}] ");
                    let clog: LogFn = Arc::new(move |msg: &str| {
                        base_log(&format!("{tag}{msg}"));
                    });
                    if probe_flag {
                        do_probe(&cfg, &clog).await
                    } else if run_flag {
                        do_run_unlocked(&cfg, city_dry_run, force_push, &clog, None).await
                    } else if digest_flag {
                        do_weekend_digest_unlocked(&cfg, city_dry_run, refresh, &clog, None).await
                    } else {
                        do_plan(&cfg, &clog).await
                    }
                });
            }

            let mut first_err = 0i32;
            while let Some(res) = set.join_next().await {
                match res {
                    Ok(c) if c != 0 && first_err == 0 => first_err = c,
                    Err(_) if first_err == 0 => first_err = EXIT_FAIL,
                    _ => {}
                }
            }
            first_err
        }
    };

    if code != 0 {
        process::exit(code);
    }
}
