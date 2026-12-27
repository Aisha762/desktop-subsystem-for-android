//! What Windows has in a page of a section after its memory was discarded.
//!
//! The kernel's records of its free pages are given back with `DiscardVirtualMemory`, and the kernel takes a page
//! of them for one that reads as it was or as zeros. Windows says no more than that it is undefined. A page that
//! was written to the paging file, came back and was changed since has an older copy there, and what is asked here
//! is whether a discarded page reads as that copy once its memory was taken for something else.
//!
//! Each page of a section is written (1), leaves memory, is written again (2), is discarded, leaves memory once
//! more and is read. Memory is left by filling the computer's, so this is for a computer that nobody uses:
//!
//!   older fill [<MiB to leave free>]
//!
//! On one that somebody uses it asks the same of its own pages alone, which are 112 MiB:
//!
//!   older own <minutes>
//!
//! It takes them out of its working set, at the lowest priority that memory has, and waits so many minutes at most,
//! each of the two times, until Windows has put them away by itself. It says how many went where, as Windows tells
//! it. Where memory is plentiful few or none go, and then what is read says nothing.
//!
//! What it finds does not make it fail.

#[cfg(windows)]
fn main() {
    probe::main();
}

#[cfg(not(windows))]
fn main() {
    println!("only Windows discards memory this way");
}

#[cfg(windows)]
mod probe {
    use std::ptr::{null, null_mut};
    use std::time::{Duration, Instant};
    use windows_sys::Win32::Foundation::{HANDLE, INVALID_HANDLE_VALUE};
    use windows_sys::Win32::System::Memory::{
        CreateFileMappingW, DiscardVirtualMemory, MapViewOfFile, SetProcessWorkingSetSizeEx,
        VirtualAlloc, VirtualFree, FILE_MAP_WRITE, MEM_COMMIT, MEM_RELEASE, MEM_RESERVE,
        PAGE_READWRITE,
    };
    use windows_sys::Win32::System::ProcessStatus::{
        K32EmptyWorkingSet, K32QueryWorkingSetEx, PSAPI_WORKING_SET_EX_INFORMATION,
    };
    use windows_sys::Win32::System::SystemInformation::{GlobalMemoryStatusEx, MEMORYSTATUSEX};
    use windows_sys::Win32::System::Threading::{
        GetCurrentProcess, ProcessMemoryPriority, SetProcessInformation,
        MEMORY_PRIORITY_INFORMATION, MEMORY_PRIORITY_VERY_LOW,
    };

    const PAGE: usize = 4096;
    /// Pages of each case.
    const PAGES: usize = 4096;
    const PIECE: usize = 64 << 20;

    /// What is done with the pages of a case between the first time they leave memory and the second.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    enum Case {
        /// Written again, and not discarded: they have to read as that.
        Kept,
        /// Written again and discarded.
        Discarded,
        /// The same, and read at once.
        ReadAtOnce,
        /// The same, and one word of eight is written after.
        PartWritten,
        /// Overwritten with zeros and discarded.
        ZeroedFirst,
        /// Written through another view and discarded through this one, as a guest process writes them.
        OtherView,
        /// Only read after they came back, and discarded.
        OnlyRead,
    }

    const CASES: [Case; 7] = [
        Case::Kept,
        Case::Discarded,
        Case::ReadAtOnce,
        Case::PartWritten,
        Case::ZeroedFirst,
        Case::OtherView,
        Case::OnlyRead,
    ];

    fn view(section: HANDLE) -> *mut u8 {
        // SAFETY: a new view of the whole section, which is never taken away.
        let view = unsafe { MapViewOfFile(section, FILE_MAP_WRITE, 0, 0, 0) };
        assert!(!view.Value.is_null(), "{}", std::io::Error::last_os_error());
        view.Value.cast()
    }

    /// The first and the last word of each page of the case say what was written last.
    fn write(view: *mut u8, what: u64) {
        for page in 0..PAGES {
            // SAFETY: inside the case's part of the view.
            unsafe {
                let words = view.add(page * PAGE).cast::<u64>();
                words.write_volatile(what);
                words.add(PAGE / 8 - 1).write_volatile(what);
            }
        }
    }

    /// How many pages read as zeros, as the first and as the second time, and as anything else.
    fn read(view: *const u8) -> [usize; 4] {
        let mut found = [0; 4];
        for page in 0..PAGES {
            // SAFETY: as above.
            let words = unsafe {
                let words = view.add(page * PAGE).cast::<u64>();
                [
                    words.read_volatile(),
                    words.add(PAGE / 8 - 1).read_volatile(),
                ]
            };
            found[match words {
                [0, 0] => 0,
                [1, 1] => 1,
                [2, 2] => 2,
                _ => 3,
            }] += 1;
        }
        found
    }

    fn memory() -> MEMORYSTATUSEX {
        // SAFETY: a plain structure of the size it says, which the call fills.
        unsafe {
            let mut now: MEMORYSTATUSEX = std::mem::zeroed();
            now.dwLength = size_of::<MEMORYSTATUSEX>() as u32;
            assert_ne!(GlobalMemoryStatusEx(&mut now), 0);
            now
        }
    }

    /// Takes this process's pages out of its working set and has other memory take their place: all but
    /// `leave` bytes of the computer's are filled with what cannot be compressed, twice over.
    fn leave_memory(leave: u64) {
        // SAFETY: only the working set is emptied.
        unsafe { SetProcessWorkingSetSizeEx(GetCurrentProcess(), usize::MAX, usize::MAX, 0) };
        let (mut pieces, mut seed, since) = (Vec::new(), 0x9e37_79b9_7f4a_7c15u64, Instant::now());
        let mut fill = |piece: *mut u64| {
            for at in 0..PIECE / 8 {
                seed ^= seed << 13;
                seed ^= seed >> 7;
                seed ^= seed << 17;
                // SAFETY: inside the piece.
                unsafe { piece.add(at).write_volatile(seed) };
            }
        };
        let mut more = 0;
        while more < 16 {
            // Some more than that: what Windows has yet to write out counts as used for a while.
            more += usize::from(memory().ullAvailPhys <= leave);
            // SAFETY: new memory of this function's own.
            let piece =
                unsafe { VirtualAlloc(null(), PIECE, MEM_RESERVE | MEM_COMMIT, PAGE_READWRITE) };
            if piece.is_null() {
                break;
            }
            fill(piece.cast());
            pieces.push(piece);
        }
        println!(
            "filled {} MiB in {:.1} s; {} MiB free, {} MiB promised beyond that",
            (pieces.len() * PIECE) >> 20,
            since.elapsed().as_secs_f32(),
            memory().ullAvailPhys >> 20,
            {
                let now = memory();
                (now.ullTotalPageFile - now.ullAvailPageFile)
                    .saturating_sub(now.ullTotalPhys - now.ullAvailPhys)
                    >> 20
            }
        );
        for piece in pieces {
            // SAFETY: made above.
            unsafe { VirtualFree(piece, 0, MEM_RELEASE) };
        }
    }

    /// How this process has its pages leave memory.
    #[derive(Clone, Copy)]
    enum Leaves {
        /// By filling the computer's but for so many bytes.
        Fill(u64),
        /// By waiting for so long at most.
        Waits(Duration),
    }

    /// Where the pages of a case are that this process does not have in its working set: in memory still, in the
    /// paging file or what Windows compresses, or nowhere.
    fn places(view: *const u8) -> [usize; 3] {
        let mut pages: Vec<_> = (0..PAGES)
            .map(|page| PSAPI_WORKING_SET_EX_INFORMATION {
                VirtualAddress: view.wrapping_add(page * PAGE).cast_mut().cast(),
                // SAFETY: plain bits, which the call writes.
                VirtualAttributes: unsafe { std::mem::zeroed() },
            })
            .collect();
        // SAFETY: room of the size that is said.
        let told = unsafe {
            K32QueryWorkingSetEx(
                GetCurrentProcess(),
                pages.as_mut_ptr().cast(),
                size_of_val(&pages[..]) as u32,
            )
        };
        assert_ne!(told, 0, "{}", std::io::Error::last_os_error());
        let mut found = [0; 3];
        for page in pages {
            // SAFETY: both views of the union are the same word.
            let flags = unsafe { page.VirtualAttributes.Flags };
            // The lowest bit says that the page is in the working set. Bits 22 and 23 say otherwise where it is.
            found[match (flags & 1, flags >> 22 & 3) {
                (0, 2) => 1,
                (0, 0) => 2,
                _ => 0,
            }] += 1;
        }
        found
    }

    /// Has the pages leave memory, by which way that is, and says of each case where they are then.
    fn leave(how: Leaves, view: *mut u8) {
        let most = match how {
            Leaves::Fill(leave) => return leave_memory(leave),
            Leaves::Waits(most) => most,
        };
        let since = Instant::now();
        let all = || {
            CASES.map(|case| {
                // SAFETY: inside the view.
                places(unsafe { view.add(case as usize * PAGES * PAGE) })
            })
        };
        loop {
            // SAFETY: only the working set is emptied.
            unsafe { K32EmptyWorkingSet(GetCurrentProcess()) };
            if all().iter().all(|&[here, ..]| here == 0) || since.elapsed() >= most {
                break;
            }
            // Nothing says that a page of another list than this process's went.
            std::thread::sleep(Duration::from_secs(1));
        }
        println!("after {:.0} s:", since.elapsed().as_secs_f32());
        for (case, [here, away, nowhere]) in CASES.into_iter().zip(all()) {
            println!("  {case:?}: {here} in memory, {away} put away, {nowhere} nowhere");
        }
    }

    pub fn main() {
        let mut words = std::env::args().skip(1);
        let (what, number) = (words.next(), words.next().and_then(|it| it.parse().ok()));
        let how = match (what.as_deref(), number) {
            (Some("fill"), leave) => Leaves::Fill(leave.unwrap_or(256) << 20),
            (Some("own"), Some(minutes)) => Leaves::Waits(Duration::from_secs(minutes * 60)),
            _ => {
                println!("older own <minutes>, or for a computer that nobody uses, whose memory it fills: older fill [<MiB to leave free>]");
                return;
            }
        };
        if let Leaves::Waits(_) = how {
            let lowest = MEMORY_PRIORITY_INFORMATION {
                MemoryPriority: MEMORY_PRIORITY_VERY_LOW,
            };
            // SAFETY: a structure of the size that is said, of this process alone.
            let done = unsafe {
                SetProcessInformation(
                    GetCurrentProcess(),
                    ProcessMemoryPriority,
                    (&raw const lowest).cast(),
                    size_of_val(&lowest) as u32,
                )
            };
            assert_ne!(done, 0, "{}", std::io::Error::last_os_error());
        }
        let len = CASES.len() * PAGES * PAGE;
        // SAFETY: a new section of the paging file.
        let section = unsafe {
            CreateFileMappingW(
                INVALID_HANDLE_VALUE,
                null(),
                PAGE_READWRITE,
                0,
                len as u32,
                null_mut::<u16>(),
            )
        };
        assert!(!section.is_null(), "{}", std::io::Error::last_os_error());
        let (one, other) = (view(section), view(section));
        // SAFETY: inside the views.
        let of = |view: *mut u8, at: usize| unsafe { view.add(at * PAGES * PAGE) };
        for at in 0..CASES.len() {
            write(of(one, at), 1);
        }
        leave(how, one);
        for (at, case) in CASES.into_iter().enumerate() {
            let its = of(one, at);
            match case {
                Case::OtherView => write(of(other, at), 2),
                Case::ZeroedFirst => write(its, 0),
                Case::OnlyRead => {
                    read(its);
                }
                _ => write(its, 2),
            }
            if case == Case::Kept {
                continue;
            }
            // SAFETY: the case's own pages, whose contents nobody needs.
            let error = unsafe { DiscardVirtualMemory(its.cast(), PAGES * PAGE) };
            assert_eq!(error, 0, "{case:?}");
            match case {
                Case::ReadAtOnce => println!("{case:?}, at once: {}", said(read(its))),
                Case::PartWritten => {
                    for page in (0..PAGES).step_by(8) {
                        // SAFETY: inside the case's pages. A word that nothing else here looks at.
                        unsafe { its.add(page * PAGE + 2048).write_volatile(7) };
                    }
                }
                _ => {}
            }
        }
        leave(how, one);
        for (at, case) in CASES.into_iter().enumerate() {
            println!("{case:?}: {}", said(read(of(one, at))));
        }
    }

    fn said([zeros, first, second, else_]: [usize; 4]) -> String {
        format!("of {PAGES} pages {zeros} read as zeros, {second} as written last, {first} AS WRITTEN BEFORE THAT, {else_} as something else")
    }
}
