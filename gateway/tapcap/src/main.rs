use anyhow::{Context, Result};
use clap::Parser;
use crossbeam_channel::{bounded, Receiver, RecvTimeoutError, TrySendError};
use pcap::{Capture, Linktype, Packet, PacketHeader, Savefile};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Arc,
    },
    thread,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

#[derive(Parser, Debug)]
#[command(version, about = "Capture mirrored traffic into rotating pcap files")]
struct Args {
    #[arg(short, long)]
    iface: String,
    #[arg(short, long, default_value = "/var/lib/tapcap")]
    out_dir: PathBuf,
    #[arg(long, default_value_t = 60)]
    rotate_secs: u64,
    #[arg(long, default_value_t = 512)]
    rotate_mb: u64,
    #[arg(long, default_value_t = 65535)]
    snaplen: i32,
    #[arg(long, default_value_t = 256)]
    buffer_mb: i32,
    #[arg(long, default_value_t = 200_000)]
    queue: usize,
    #[arg(long)]
    filter: Option<String>,
}

struct Pkt {
    header: PacketHeader,
    data: Vec<u8>,
}

struct OpenFile {
    sf: Savefile,
    path: PathBuf,
    started: Instant,
    bytes: u64,
}

fn main() -> Result<()> {
    let args = Args::parse();
    let running = Arc::new(AtomicBool::new(true));
    {
        let r = running.clone();
        ctrlc::set_handler(move || r.store(false, Ordering::SeqCst))
            .context("installing signal handler")?;
    }

    let mut cap = Capture::from_device(args.iface.as_str())
        .context("opening device")?
        .promisc(true)
        .snaplen(args.snaplen)
        .buffer_size(args.buffer_mb * 1024 * 1024)
        .timeout(100)
        .immediate_mode(false)
        .open()
        .with_context(|| format!("activating capture on {}", args.iface))?
        .setnonblock()?;

    if let Some(f) = &args.filter {
        cap.filter(f, true).context("compiling BPF filter")?;
    }
    let linktype = cap.get_datalink();

    let (tx, rx) = bounded::<Pkt>(args.queue);
    let queue_drops = Arc::new(AtomicU64::new(0));

    let writer = {
        let out = args.out_dir.clone();
        let rotate = Duration::from_secs(args.rotate_secs);
        let max_bytes = args.rotate_mb * 1024 * 1024;
        thread::Builder::new()
            .name("writer".into())
            .spawn(move || writer_loop(rx, out, linktype, rotate, max_bytes))?
    };

    eprintln!("tapcap: capturing on {} -> {}", args.iface, args.out_dir.display());
    let mut last_stats = Instant::now();
    let mut seen: u64 = 0;

    while running.load(Ordering::Relaxed) {
        match cap.next_packet() {
            Ok(p) => {
                seen += 1;
                let pkt = Pkt { header: *p.header, data: p.data.to_vec() };
                if let Err(TrySendError::Full(_)) = tx.try_send(pkt) {
                    queue_drops.fetch_add(1, Ordering::Relaxed);
                }
            }
            Err(pcap::Error::TimeoutExpired) => thread::sleep(Duration::from_millis(1)),
            Err(e) => return Err(e).context("capture error"),
        }
        if last_stats.elapsed() >= Duration::from_secs(10) {
            if let Ok(s) = cap.stats() {
                eprintln!(
                    "stats: seen={} kernel_recv={} kernel_drop={} if_drop={} queue_drop={}",
                    seen, s.received, s.dropped, s.if_dropped,
                    queue_drops.load(Ordering::Relaxed)
                );
            }
            last_stats = Instant::now();
        }
    }

    eprintln!("tapcap: shutting down, finalizing current file");
    drop(tx);
    writer.join().expect("writer thread panicked")?;
    Ok(())
}

fn writer_loop(
    rx: Receiver<Pkt>,
    out: PathBuf,
    linktype: Linktype,
    rotate: Duration,
    max_bytes: u64,
) -> Result<()> {
    let tmp = out.join("tmp");
    let ready = out.join("ready");
    fs::create_dir_all(&tmp)?;
    fs::create_dir_all(&ready)?;
    let dead = Capture::dead(linktype)?;
    let mut cur: Option<OpenFile> = None;

    loop {
        let msg = rx.recv_timeout(Duration::from_millis(500));
        let rotate_now = cur
            .as_ref()
            .map_or(false, |f| f.started.elapsed() >= rotate || f.bytes >= max_bytes);
        if rotate_now {
            finish(cur.take(), &ready)?;
        }
        match msg {
            Ok(pkt) => {
                if cur.is_none() {
                    let ms = SystemTime::now().duration_since(UNIX_EPOCH)?.as_millis();
                    let path = tmp.join(format!("cap-{ms}.pcap"));
                    let sf = dead.savefile(&path).context("creating pcap file")?;
                    cur = Some(OpenFile { sf, path, started: Instant::now(), bytes: 24 });
                }
                let f = cur.as_mut().expect("file is open");
                f.sf.write(&Packet::new(&pkt.header, &pkt.data));
                f.bytes += 16 + pkt.data.len() as u64;
            }
            Err(RecvTimeoutError::Timeout) => {}
            Err(RecvTimeoutError::Disconnected) => {
                finish(cur.take(), &ready)?;
                return Ok(());
            }
        }
    }
}

fn finish(cur: Option<OpenFile>, ready: &Path) -> Result<()> {
    if let Some(mut f) = cur {
        f.sf.flush()?;
        drop(f.sf);
        let dest = ready.join(f.path.file_name().expect("file name"));
        fs::rename(&f.path, &dest)?;
        eprintln!("ready: {}", dest.display());
    }
    Ok(())
}
