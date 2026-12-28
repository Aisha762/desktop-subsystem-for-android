//! The system's disk as it is published to come in pieces: one file of bundles, and an index of it.
//!
//! The disk is cut in pieces of 64 KiB (`dsx/files/pieces.rs`). Each piece that is anywhere on it is
//! published once, some of them compressed together as a bundle. The order of the bundles is not the
//! disk's: what a start of Android reads comes first, so it is one stretch of the file to download. The
//! index says which bundle holds each piece of the disk, and what each piece is, so an update finds what
//! it has already by the pieces' sums, wherever they were ([`Index::changed`]).
//!
//! `guest/image/pack-pieces.py` writes both. The index is small and is read whole; its SHA-256 is what is
//! signed. All its numbers are little-endian:
//!
//! ```text
//! 8 bytes    "dsabndl1"
//! u64        the disk's length: a whole number of pieces
//! u32        how many pieces a bundle holds; the last one may hold fewer
//! u32        how many pieces are published
//! u32 ..     for each piece of the disk, which of the published ones it is; all ones for one of zeros,
//!            which is not published
//! u32 ..     for each bundle, how long it is in the file; the bundles follow each other
//! ..         the list of the SHA-256 of each piece of the disk (`dsx_files::pieces::Sums`)
//! ```
//!
//! No image is published so yet: the Image test makes both files and compares the disk made from them.

use std::collections::BTreeSet;
use std::io;
use std::ops::Range;

use dsx_files::bytes::Bytes;
use dsx_files::folder::Sparse;
use dsx_files::pieces::{place, Sum, Sums, PIECE};
use ruzstd::decoding::FrameDecoder;
use sha2::{Digest, Sha256};

const MAGIC: &[u8; 8] = b"dsabndl1";
const HEAD: usize = 24;
/// A piece that holds zeros only.
const ZEROS: u32 = u32::MAX;
/// The most pieces a bundle may hold, so that a broken index asks for no more memory than that.
const MOST: u32 = 64;

fn wrong(why: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidData, why.into())
}

/// Which bundle holds each piece of the disk, and what each piece is.
#[derive(Debug)]
pub struct Index {
    /// Which published piece each piece of the disk is.
    published: Vec<u32>,
    /// How many are published, and how many of them a bundle holds.
    count: u32,
    in_each: u32,
    /// Where each bundle is in the file.
    places: Vec<Range<u64>>,
    sums: Sums,
}

impl Index {
    /// The index in `bytes`, which is the one that `known` is the SHA-256 of, or none.
    pub fn read(bytes: &[u8], known: &Sum) -> io::Result<Self> {
        if Sha256::digest(bytes)[..] != known[..] {
            return Err(wrong(
                "the index is not the one that was made for this image",
            ));
        }
        Self::parse(bytes).ok_or_else(|| wrong("the index is of a form that is not known here"))
    }

    fn parse(bytes: &[u8]) -> Option<Self> {
        let (head, rest) = bytes.split_at_checked(HEAD)?;
        let length = u64::from_le_bytes(head.strip_prefix(MAGIC)?.first_chunk().copied()?);
        let number = |at: usize| Some(u32::from_le_bytes(*head.get(at..)?.first_chunk()?));
        let (in_each, count) = (number(16)?, number(20)?);
        if !(1..=MOST).contains(&in_each) || length % PIECE != 0 {
            return None;
        }
        let numbers = |bytes: &[u8]| -> Vec<u32> {
            let each = bytes.chunks_exact(4);
            each.map(|four| u32::from_le_bytes([four[0], four[1], four[2], four[3]]))
                .collect()
        };
        let pieces = usize::try_from(length / PIECE).ok()?;
        let (published, rest) = rest.split_at_checked(pieces.checked_mul(4)?)?;
        let published = numbers(published);
        let (lengths, sums) = rest.split_at_checked(count.div_ceil(in_each) as usize * 4)?;
        if published.iter().any(|one| *one >= count && *one != ZEROS) {
            return None;
        }
        let mut end = 0u64;
        let places = numbers(lengths).into_iter().map(|length| {
            let start = end;
            end += u64::from(length);
            start..end
        });
        let places = places.collect();
        let sums = Sums::read(sums.to_vec(), &Sha256::digest(sums).into()).ok()?;
        (sums.length() == length).then_some(Self {
            published,
            count,
            in_each,
            places,
            sums,
        })
    }

    /// How long the disk is.
    pub fn length(&self) -> u64 {
        self.sums.length()
    }

    pub fn sums(&self) -> &Sums {
        &self.sums
    }

    /// Which bundle holds the piece `piece` of the disk. `None` for one of zeros, which is made without
    /// one, and past the disk's end.
    pub fn bundle_of(&self, piece: u64) -> Option<usize> {
        let one = *self.published.get(usize::try_from(piece).ok()?)?;
        (one != ZEROS).then_some((one / self.in_each) as usize)
    }

    /// Where a bundle is in the file.
    pub fn place(&self, bundle: usize) -> Option<Range<u64>> {
        self.places.get(bundle).cloned()
    }

    /// The pieces in a bundle, one after the other, out of `bytes`, which are all of it.
    pub fn unpack(&self, bundle: usize, bytes: &[u8]) -> io::Result<Vec<u8>> {
        let before = bundle as u64 * u64::from(self.in_each);
        let pieces = u64::from(self.count).saturating_sub(before);
        let mut whole = vec![0; (pieces.min(u64::from(self.in_each)) * PIECE) as usize];
        let length = FrameDecoder::new().decode_all(bytes, &mut whole);
        match length {
            Ok(length) if length == whole.len() => Ok(whole),
            Ok(length) => Err(wrong(format!("the bundle {bundle} holds {length} bytes"))),
            Err(why) => Err(wrong(format!("the bundle {bundle} is broken: {why}"))),
        }
    }

    /// The piece `piece` of the disk out of the pieces of its bundle ([`Index::unpack`]). An error when it
    /// is not what the index says of it.
    pub fn piece<'a>(&self, piece: u64, unpacked: &'a [u8]) -> io::Result<&'a [u8]> {
        let one = usize::try_from(piece)
            .ok()
            .and_then(|at| self.published.get(at));
        let one = one.filter(|one| **one != ZEROS).copied();
        let at = one.map(|one| (one % self.in_each) as usize * PIECE as usize);
        at.and_then(|at| unpacked.get(at..at + PIECE as usize))
            .filter(|bytes| self.sums.is(piece, bytes))
            .ok_or_else(|| wrong(format!("the piece {piece} is not the one of this image")))
    }

    /// The pieces that `older` has nowhere: what an update to this disk needs from its publisher.
    pub fn changed(&self, older: &Index) -> Vec<u64> {
        let there: BTreeSet<&[u8]> = older.sums.each().collect();
        let each = self.sums.each().zip(&self.published).enumerate();
        each.filter(|(_, (sum, one))| **one != ZEROS && !there.contains(sum))
            .map(|(piece, _)| piece as u64)
            .collect()
    }

    /// Writes all of the disk to `disk`, which is as long as it and holds nothing yet, from the bundles in
    /// `file`. A piece of zeros stays a hole.
    pub fn write_disk(&self, file: &dyn Bytes, disk: &Sparse) -> io::Result<()> {
        let mut of_bundle = vec![Vec::new(); self.places.len()];
        let zeros = vec![0; PIECE as usize];
        for piece in 0..self.sums.count() {
            match self.bundle_of(piece) {
                Some(bundle) => of_bundle[bundle].push(piece),
                None if self.sums.is(piece, &zeros) => {}
                None => return Err(wrong(format!("the piece {piece} is not published"))),
            }
        }
        file.read_each(&self.places, &mut |bundle, bytes| {
            let unpacked = self.unpack(bundle, &bytes)?;
            for &piece in &of_bundle[bundle] {
                let at = place(piece, self.length()).start;
                disk.write(at, self.piece(piece, &unpacked)?)?;
            }
            Ok(())
        })
    }
}
