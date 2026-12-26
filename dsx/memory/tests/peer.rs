//! What the kernel's process takes of another process's handles, by the numbers that one says.
#![cfg(windows)]

use dsx_memory::peer::Right;
use dsx_memory::{Peer, Pool, PAGE, VIEW};
use std::fs::File;
use std::io::ErrorKind;
use std::os::windows::io::{AsRawHandle, BorrowedHandle, FromRawHandle};
use std::process::{Child, Command, Stdio};

/// A process that waits until its input ends.
fn other() -> Child {
    (Command::new("cmd").args(["/d", "/c", "pause"]))
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .spawn()
        .unwrap()
}

#[test]
fn nfr5_a_number_that_is_no_handle_of_the_other_process_is_refused() {
    let mut child = other();
    let peer = Peer::of(&child).unwrap();
    for at in [0, -1, -2, -3, -4, -5, -6, isize::MIN] {
        for number in [at as usize, at as u32 as usize] {
            let said = peer.fetch(number).unwrap_err();
            assert_eq!(said.kind(), ErrorKind::InvalidInput, "{number:#x}");
            let said = peer.take_over(number).unwrap_err();
            assert_eq!(said.kind(), ErrorKind::InvalidInput, "{number:#x}");
            peer.take(number);
        }
    }
    assert!(child.try_wait().unwrap().is_none(), "it goes on");
    child.kill().unwrap();
    child.wait().unwrap();
}

#[test]
fn x_fr7_a_handle_that_is_taken_over_is_gone_from_the_other_process() {
    let mut child = other();
    let peer = Peer::of(&child).unwrap();
    let file = (File::options().read(true).write(true))
        .open("NUL")
        .unwrap();
    let theirs = (peer.give(file.as_raw_handle() as usize, Right::Talk)).unwrap();
    let own = |handle: usize| {
        // SAFETY: made just now, and nobody else has it.
        drop(unsafe { File::from_raw_handle(handle as _) });
    };
    own(peer.fetch(theirs).unwrap());
    // It was only copied, so it is there still.
    own(peer.take_over(theirs).unwrap());
    assert!(peer.fetch(theirs).is_err(), "the other process has it");
    child.kill().unwrap();
    child.wait().unwrap();
}

/// The kernel's code reads and writes the kernel's memory in every guest process, so a page that the
/// kernel frees is held by others too. Here the other is a second view in this process.
#[test]
fn nfr1_a_freed_page_that_a_process_holds_is_let_go_of_from_outside_and_reads_as_zeros() {
    const PAGES: usize = (VIEW / PAGE) as usize;
    let pool = Pool::create(4 * VIEW).unwrap();
    pool.commit(0, VIEW).unwrap();
    pool.write(0, &[7; VIEW as usize]).unwrap();
    let there = Pool::open(pool.len()).unwrap();
    pool.give_beside(&there, 0).unwrap();
    let base = there.address(0);
    // SAFETY: the piece is shown there for as long as `there` is, and only this thread uses it.
    let read = |page: usize| unsafe { base.add(page * PAGE as usize).read_volatile() };
    let held = |of: &Pool| {
        let mut held = [2; PAGES];
        of.pages_held(0, &mut held);
        held
    };
    for page in 0..PAGES {
        assert_eq!(read(page), 7);
    }
    assert_eq!(held(&there), [1; PAGES]);

    // What the kernel's process alone gives back stays with the other.
    pool.empty(PAGE, 2 * PAGE).unwrap();
    assert_eq!(held(&there)[1..3], [1, 1]);

    // SAFETY: the pseudo handle of this process is always there.
    let own = Peer::of(&unsafe { BorrowedHandle::borrow_raw(-1isize as _) }).unwrap();
    assert!(own.worked().is_some_and(|it| it != 0));
    own.rest(base as u64, VIEW);
    assert_eq!(held(&there), [0; PAGES]);
    pool.empty(PAGE, 2 * PAGE).unwrap();
    let mut kept = [1; PAGES];
    kept[1..3].fill(0);
    assert_eq!(held(&pool), kept);

    // The view is as it was: the freed pages are zeros there, and the others keep what is in them.
    for (page, kept) in kept.into_iter().enumerate() {
        assert_eq!(read(page), 7 * kept, "page {page}");
    }
}
