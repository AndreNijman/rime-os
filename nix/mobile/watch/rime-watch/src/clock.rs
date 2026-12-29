//! Alarms and timers, carried between rime-clock and the watch. Both have rules for joining two lists; this has none.

use std::sync::Arc;

use anyhow::{Context, Result};
use serde::Deserialize;
use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tokio::sync::{mpsc::UnboundedSender, watch};

use crate::hub::Event;

#[derive(Deserialize)]
struct Told {
    t: String,
    #[serde(default)]
    items: Vec<Value>,
}

/// The watch's latest list, until rime-clock has been given it. A newer one holds all that an older one did.
#[derive(Clone)]
pub struct Clock(Arc<watch::Sender<Option<Vec<Value>>>>);

impl Clock {
    pub fn new() -> Clock {
        Clock(Arc::new(watch::Sender::new(None)))
    }

    pub fn send(&self, items: Vec<Value>) {
        self.0.send_replace(Some(items));
    }

    pub async fn run(self, events: UnboundedSender<Event>) -> Result<()> {
        let stream = UnixStream::connect(crate::home("XDG_RUNTIME_DIR", ".").join("rime-clock.sock")).await.context("rime-clock.sock")?;
        let (r, mut w) = stream.into_split();
        let mut lines = BufReader::new(r).lines();
        let mut theirs = self.0.subscribe();
        theirs.mark_changed();
        let mut last = None;
        loop {
            tokio::select! {
                l = lines.next_line() => {
                    let told: Told = serde_json::from_str(&l?.context("rime-clock went away")?)?;
                    // Told again of everything when another program joins it, or when only the ringing changed.
                    if told.t == "clock" && last.as_ref() != Some(&told.items) {
                        let _ = events.send(Event::Clock(told.items.clone()));
                        last = Some(told.items);
                    }
                }
                _ = theirs.changed() => {
                    let items = theirs.borrow_and_update().clone();
                    if let Some(items) = items {
                        w.write_all(&crate::proto::line(&crate::proto::ToWatch::Clock { items })).await?;
                    }
                }
            }
        }
    }
}
