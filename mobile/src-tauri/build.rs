fn main() {
    println!("cargo:rerun-if-changed=resources/agy2-mobile-compact-v1.tar.gz");
    tauri_build::build();
}
