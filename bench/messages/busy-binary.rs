// Eight threads write a small script, start it and look whether that worked, as tests with a stand-in program do.
//   rustc -O busy-binary.rs && ./busy-binary plain FOLDER SECONDS
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::PathBuf;
use std::process::Command;
use std::sync::atomic::{AtomicUsize, Ordering::SeqCst};
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};

fn write(path: &PathBuf) {
    let mut f = OpenOptions::new().write(true).create(true).truncate(true).mode(0o755).open(path).unwrap();
    f.write_all(b"#!/bin/sh\nexit 0\n").unwrap();
}

fn main() {
    let a: Vec<String> = std::env::args().collect();
    let (case, dir, secs) = (a[1].clone(), PathBuf::from(&a[2]), a[3].parse::<f64>().unwrap());
    let (runs, busy, other, retried) = (Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)), Arc::new(AtomicUsize::new(0)));
    let lock = Arc::new(RwLock::new(()));
    let end = Instant::now() + Duration::from_secs_f64(secs);
    let threads: Vec<_> = (0..if case == "one-thread" { 1 } else { 8 }).map(|t| {
        let (case, dir, runs, busy, other, retried, lock) = (case.clone(), dir.clone(), runs.clone(), busy.clone(), other.clone(), retried.clone(), lock.clone());
        std::thread::spawn(move || {
            let mut n = 0;
            while Instant::now() < end {
                n += 1;
                let path = dir.join(format!("{t}-{n}"));
                match case.as_str() {
                    "rename" => { let part = dir.join(format!("{t}-{n}.part")); write(&part); fs::rename(&part, &path).unwrap(); }
                    "copy" => { // another process writes the program
                        let part = dir.join(format!("{t}-{n}.part")); write(&part);
                        let _g = lock.read().unwrap();
                        assert!(Command::new("/bin/cp").arg(&part).arg(&path).status().unwrap().success());
                    }
                    "lock" => { let _g = lock.write().unwrap(); write(&path); }
                    _ => write(&path),
                }
                let start = || {
                    let _g = if case == "lock" { Some(lock.read().unwrap()) } else { None };
                    if case == "shell" { Command::new("/bin/sh").arg(&path).spawn() } else { Command::new(&path).spawn() }
                };
                let mut r = start();
                if case == "retry" {
                    let mut tries = 0;
                    while tries < 100 && matches!(&r, Err(e) if e.raw_os_error() == Some(26)) {
                        retried.fetch_add(1, SeqCst); tries += 1;
                        std::thread::sleep(Duration::from_millis(10)); r = start();
                    }
                }
                runs.fetch_add(1, SeqCst);
                match r {
                    Ok(mut c) => { c.wait().unwrap(); }
                    Err(e) if e.raw_os_error() == Some(26) => { if busy.fetch_add(1, SeqCst) == 0 { eprintln!("{e}"); } }
                    Err(e) => { other.fetch_add(1, SeqCst); eprintln!("{e}"); }
                }
                let _ = fs::remove_file(&path);
            }
        })
    }).collect();
    for t in threads { t.join().unwrap(); }
    println!("{case}: starts {} busy {} other {} retries {}", runs.load(SeqCst), busy.load(SeqCst), other.load(SeqCst), retried.load(SeqCst));
}
