//! The network watchlist's cache of the image's app hashes: which files of the image's table get
//! a line, with the mounts and apexd's list as Android 16 and 17 have them.

use std::collections::BTreeSet;
use std::io;

use dsa_guest_channeld::apk_hashes::{cache, is_the_images, mounts, shipped_modules};

const PARTITIONS: &str = "\
21 1 254:3 / / ro,nodev,noatime shared:1 - erofs /dev/block/dm-3 ro,seclabel
22 21 0:20 / /dev rw,nosuid shared:2 - tmpfs tmpfs rw,seclabel
30 21 254:4 / /vendor ro,noatime shared:9 - erofs /dev/block/dm-4 ro,seclabel
31 21 254:5 / /product ro,noatime shared:10 - erofs /dev/block/dm-5 ro,seclabel
32 21 254:6 / /system_ext ro,noatime shared:11 - erofs /dev/block/dm-6 ro,seclabel
40 21 0:30 / /apex rw,nosuid,nodev - tmpfs tmpfs rw,seclabel
41 40 7:8 / /apex/com.android.bt@370000000 ro,nodev - ext4 /dev/block/loop1 ro,seclabel
42 40 7:8 / /apex/com.android.bt ro,nodev - ext4 /dev/block/loop1 ro,seclabel
";

const GOOGLE_APPS: &str = "\
50 21 7:9 / /mnt/dsa-gapps ro,nodev - erofs /mnt/dsa-addons/gapps.img ro
51 31 0:41 / /product/app ro,nodev - overlay overlay ro,seclabel,lowerdir=/mnt/dsa-gapps/product/app:/product/app
52 31 0:42 / /product/priv-app ro,nodev - overlay overlay ro,seclabel,lowerdir=/mnt/dsa-gapps/product/priv-app:/product/priv-app
";

const SHIPPED: &str = r#"<?xml version="1.0" encoding="utf-8"?>
<apex-info-list>
    <apex-info moduleName="com.android.bt" modulePath="/system/apex/com.android.bt.apex" preinstalledModulePath="/system/apex/com.android.bt.apex" versionCode="370000000" versionName="" isFactory="true" isActive="true" lastUpdateMillis="0" provideSharedApexLibs="false" partition="SYSTEM"/>
</apex-info-list>
"#;

/// The same module after an update: the image's is still listed, but is not the active one.
const UPDATED: &str = r#"<apex-info-list>
    <apex-info moduleName="com.android.bt" modulePath="/data/apex/active/com.android.bt@2.apex" isFactory="false" isActive="true" partition="SYSTEM"></apex-info>
    <apex-info moduleName="com.android.bt" modulePath="/system/apex/com.android.bt.apex" isFactory="true" isActive="false" partition="SYSTEM"></apex-info>
</apex-info-list>"#;

fn own(path: &str, mountinfo: &str, list: &str, there: &[&str]) -> bool {
    is_the_images(path, &mounts(mountinfo), &shipped_modules(list), &|at| {
        Ok(there.contains(&at))
    })
}

#[test]
fn nfr2_the_files_of_every_partition_are_the_images() {
    for path in [
        "/system/framework/framework-res.apk",
        "/system/app/A/A.apk",
        "/system_ext/priv-app/B/B.apk",
        "/product/app/webview/webview.apk",
        "/vendor/overlay/C.apk",
        "/apex/com.android.bt/app/Bluetooth@X/Bluetooth.apk",
    ] {
        assert!(own(path, PARTITIONS, SHIPPED, &[]), "{path}");
    }
}

#[test]
fn nfr2_an_app_google_lays_over_the_images_is_androids_to_read() {
    let mounted = format!("{PARTITIONS}{GOOGLE_APPS}");
    let webview = "/product/app/webview/webview.apk";
    assert!(own(webview, &mounted, SHIPPED, &[]));
    let googles = "/mnt/dsa-gapps/product/app/webview/webview.apk";
    assert!(!own(webview, &mounted, SHIPPED, &[googles]));
    // One that cannot be looked at might be there.
    let refused = |_: &str| Err(io::Error::from(io::ErrorKind::PermissionDenied));
    assert!(!is_the_images(
        webview,
        &mounts(&mounted),
        &BTreeSet::new(),
        &refused
    ));
}

#[test]
fn nfr2_an_updated_apex_is_androids_to_read() {
    let app = "/apex/com.android.bt/app/Bluetooth@X/Bluetooth.apk";
    assert!(!own(app, PARTITIONS, UPDATED, &[]));
    assert!(
        !own(app, PARTITIONS, "", &[]),
        "no list, so nothing says it"
    );
    let unmounted = PARTITIONS.replace("/apex/com.android.bt ", "/apex/other ");
    assert!(!own(app, &unmounted, SHIPPED, &[]));
}

#[test]
fn nfr2_a_file_with_anything_else_over_it_is_androids_to_read() {
    let app = "/product/app/A/A.apk";
    for over in [
        "60 31 0:50 / /product/app/A/A.apk rw - ext4 /dev/block/x rw\n",
        "60 31 0:50 /x /product/app/A rw - ext4 /dev/block/x rw\n",
        "60 21 0:50 / /product rw - ext4 /dev/block/x rw\n",
        // An overlay that does not show the partition's own folder.
        "60 31 0:50 / /product/app ro - overlay overlay ro,lowerdir=/a:/b\n",
    ] {
        assert!(
            !own(app, &format!("{PARTITIONS}{over}"), SHIPPED, &[]),
            "{over}"
        );
    }
    // A remounted partition: what was changed on it is in the folder above.
    let remounted = format!(
        "{PARTITIONS}60 31 0:50 / /product ro - overlay overlay \
         rw,lowerdir=/product,upperdir=/mnt/scratch/product/upper,workdir=/w\n"
    );
    let changed = "/mnt/scratch/product/upper/app/A/A.apk";
    assert!(!own(app, &remounted, SHIPPED, &[changed]));
}

#[test]
fn nfr2_the_cache_has_androids_form_and_only_files_of_the_tables_size() {
    let (a, b) = ("a".repeat(64), "B".repeat(64));
    let table = format!(
        "{a} 10 /system/app/A/A.apk\n{b} 11 /system/app/B/B.apk\n{a} 5 /system/app/C/C.apk\n\
         {a} 5 /system/app/D/D.apk\nabcd 5 /system/app/E/E.apk\n{a} 5 /system/app/F,1/F.apk\nx\n"
    );
    let made = cache(
        &table,
        &|path| path != "/system/app/D/D.apk",
        &|path| match path {
            "/system/app/A/A.apk" => Ok((10, 1230768000)),
            "/system/app/B/B.apk" => Ok((12, 1230768000)),
            _ => Err(io::Error::from(io::ErrorKind::NotFound)),
        },
    );
    assert_eq!(made.text, format!("/system/app/A/A.apk,1230768000,{a}\n"));
    assert_eq!(made.files, 1);
    assert_eq!(
        made.left.keys().map(String::as_str).collect::<Vec<_>>(),
        [
            "/system/app/B/B.apk",
            "/system/app/C/C.apk",
            "/system/app/D/D.apk",
            "/system/app/E/E.apk",
            "/system/app/F,1/F.apk",
            "x"
        ]
    );
}

#[cfg(any(target_os = "linux", target_os = "android"))]
mod files {
    use std::fs;
    use std::os::unix::fs::{MetadataExt, PermissionsExt};

    use dsa_guest_channeld::apk_hashes::{write, CACHE};

    /// Another image with an app of the same size at the same path gives another cache, with
    /// nothing of the first, although the file's time may be the same.
    #[test]
    fn nfr2_another_image_gives_another_cache() {
        let dir = std::env::temp_dir().join(format!("dsa-apk-hashes-{}", std::process::id()));
        fs::create_dir_all(&dir).unwrap();
        let app = dir.join("A.apk");
        fs::write(&app, b"four").unwrap();
        let ctime = fs::metadata(&app).unwrap().ctime();
        let text = |name: &str, text: &str| {
            let path = dir.join(name);
            fs::write(&path, text).unwrap();
            path.display().to_string()
        };
        let mountinfo = text("mountinfo", "1 0 0:1 / / ro - erofs x ro\n");
        let absent = dir.join("no-list").display().to_string();
        for hash in ["1".repeat(64), "2".repeat(64)] {
            let table = text("table", &format!("{hash} 4 {}\n", app.display()));
            let made = write(&table, &mountinfo, &absent, &dir).unwrap();
            assert_eq!(made.files, 1, "{:?}", made.left);
            let cache = dir.join(CACHE);
            assert_eq!(
                fs::read_to_string(&cache).unwrap(),
                format!("{},{ctime},{hash}\n", app.display())
            );
            assert_eq!(
                fs::metadata(&cache).unwrap().permissions().mode() & 0o777,
                0o600
            );
        }
        fs::remove_dir_all(&dir).unwrap();
    }
}
