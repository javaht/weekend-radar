//! 离线假源 —— 让 --self-test 不联网也能跑通整条链路。

use crate::core::models::Event;
use crate::sources::base::SourceResult;
use crate::sources::html_sources::ProbeOutcome;

pub struct FakeSource {
    pub fail: bool,
    pub events: Vec<Event>,
}

impl FakeSource {
    pub fn new(events: Option<Vec<Event>>, fail: bool) -> Self {
        Self {
            fail,
            events: events.unwrap_or_else(Self::default_events),
        }
    }

    pub fn default_events() -> Vec<Event> {
        vec![
            Event {
                name: "假·开源游园会".into(),
                start_date: "2026-11-14".into(),
                end_date: "2026-11-14".into(),
                venue: "通明湖会展中心".into(),
                price_text: String::new(),
                is_free: Some(true),
                category: "B".into(),
                url: "http://example.com/gotc".into(),
                source: "fake".into(),
                deadline: String::new(),
                has_goods: Some(true),
                note: "免费+市集+周边".into(),
                ..Default::default()
            }
            .finalize(),
            Event {
                name: "假·同人only".into(),
                start_date: "2026-11-07".into(),
                end_date: "2026-11-08".into(),
                venue: "某会展中心".into(),
                price_text: "¥80 预售".into(),
                is_free: Some(false),
                category: "A".into(),
                url: "http://example.com/only".into(),
                source: "fake".into(),
                deadline: String::new(),
                has_goods: Some(true),
                note: "双日".into(),
                ..Default::default()
            }
            .finalize(),
            Event {
                name: "假·半导体博览会".into(),
                start_date: "2026-11-12".into(),
                end_date: "2026-11-14".into(),
                venue: "国家会议中心".into(),
                price_text: String::new(),
                is_free: Some(true),
                category: "C".into(),
                url: "http://example.com/ic".into(),
                source: "fake".into(),
                deadline: String::new(),
                has_goods: None,
                note: "周末有场".into(),
                ..Default::default()
            }
            .finalize(),
            Event {
                name: "假·已结束活动".into(),
                start_date: "2026-09-01".into(),
                end_date: "2026-09-02".into(),
                venue: "某地".into(),
                price_text: "免费".into(),
                is_free: Some(true),
                category: "A".into(),
                url: String::new(),
                source: "fake".into(),
                note: "应被过滤".into(),
                ..Default::default()
            }
            .finalize(),
        ]
    }

    pub fn fetch(&self) -> SourceResult {
        if self.fail {
            return SourceResult::err("fake", "自测模拟失败", false, 0);
        }
        SourceResult::ok("fake", self.events.clone(), "离线假数据", false, 0)
    }

    pub fn probe(&self) -> ProbeOutcome {
        ProbeOutcome {
            ok: !self.fail,
            status: 200,
            bytes: 0,
            note: "离线假数据（不联网）".into(),
        }
    }
}
