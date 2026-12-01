use std::env;
use std::fs::{self, OpenOptions};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::io::AsRawHandle;
#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

#[cfg(windows)]
mod win_job {
    use std::ffi::c_void;
    use std::mem::size_of;
    use std::ptr::null_mut;

    const JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS: u32 = 9;
    const JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: u32 = 0x0000_2000;

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectBasicLimitInformation {
        per_process_user_time_limit: i64,
        per_job_user_time_limit: i64,
        limit_flags: u32,
        minimum_working_set_size: usize,
        maximum_working_set_size: usize,
        active_process_limit: u32,
        affinity: usize,
        priority_class: u32,
        scheduling_class: u32,
    }

    #[repr(C)]
    #[derive(Default)]
    struct IoCounters {
        read_operation_count: u64,
        write_operation_count: u64,
        other_operation_count: u64,
        read_transfer_count: u64,
        write_transfer_count: u64,
        other_transfer_count: u64,
    }

    #[repr(C)]
    #[derive(Default)]
    struct JobObjectExtendedLimitInformation {
        basic_limit_information: JobObjectBasicLimitInformation,
        io_info: IoCounters,
        process_memory_limit: usize,
        job_memory_limit: usize,
        peak_process_memory_used: usize,
        peak_job_memory_used: usize,
    }

    #[link(name = "kernel32")]
    extern "system" {
        fn CreateJobObjectW(lp_job_attributes: *mut c_void, lp_name: *const u16) -> *mut c_void;
        fn SetInformationJobObject(
            h_job: *mut c_void,
            job_object_information_class: u32,
            lp_job_object_information: *const c_void,
            cb_job_object_information_length: u32,
        ) -> i32;
        fn AssignProcessToJobObject(h_job: *mut c_void, h_process: *mut c_void) -> i32;
        fn CloseHandle(h_object: *mut c_void) -> i32;
    }

    pub struct KillOnCloseJob {
        handle: *mut c_void,
    }

    // SAFETY: Win32 Job Object handles are process-global kernel handles safe to transfer across threads.
    unsafe impl Send for KillOnCloseJob {}

    impl KillOnCloseJob {
        pub fn attach(process_handle: *mut c_void) -> Option<Self> {
            unsafe {
                let job = CreateJobObjectW(null_mut(), std::ptr::null());
                if job.is_null() {
                    return None;
                }
                let mut info = JobObjectExtendedLimitInformation::default();
                info.basic_limit_information.limit_flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
                let ok_set = SetInformationJobObject(
                    job,
                    JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    &info as *const _ as *const c_void,
                    size_of::<JobObjectExtendedLimitInformation>() as u32,
                );
                if ok_set == 0 {
                    CloseHandle(job);
                    return None;
                }
                let ok_assign = AssignProcessToJobObject(job, process_handle);
                if ok_assign == 0 {
                    CloseHandle(job);
                    return None;
                }
                Some(Self { handle: job })
            }
        }
    }

    impl Drop for KillOnCloseJob {
        fn drop(&mut self) {
            if !self.handle.is_null() {
                unsafe {
                    CloseHandle(self.handle);
                }
                self.handle = null_mut();
            }
        }
    }
}

#[cfg(windows)]
fn generate_csprng_hex_32() -> String {
    #[link(name = "bcrypt")]
    extern "system" {
        fn BCryptGenRandom(
            h_algorithm: *mut std::ffi::c_void,
            pb_buffer: *mut u8,
            cb_buffer: u32,
            dw_flags: u32,
        ) -> i32;
    }
    const BCRYPT_USE_SYSTEM_PREFERRED_RNG: u32 = 0x0000_0002;
    let mut buf = [0u8; 32];
    let status = unsafe {
        BCryptGenRandom(
            std::ptr::null_mut(),
            buf.as_mut_ptr(),
            buf.len() as u32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    };
    if status != 0 {
        let now = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        for (i, b) in buf.iter_mut().enumerate() {
            *b = ((now >> ((i % 16) * 4)) ^ (std::process::id() as u128) ^ (i as u128 * 37)) as u8;
        }
    }
    buf.iter().map(|b| format!("{:02x}", b)).collect()
}

#[cfg(not(windows))]
fn generate_csprng_hex_32() -> String {
    let mut buf = [0u8; 32];
    if let Ok(mut f) = fs::File::open("/dev/urandom") {
        let _ = f.read_exact(&mut buf);
    }
    buf.iter().map(|b| format!("{:02x}", b)).collect()
}

pub struct SidecarManager {
    child: Option<Child>,
    #[cfg(windows)]
    job: Option<win_job::KillOnCloseJob>,
    pub port: u16,
    pub auth_token: String,
    pub data_dir: PathBuf,
    pub log_file: PathBuf,
    pub mode_label: String,
}

impl SidecarManager {
    pub fn new() -> Self {
        let data_dir = resolve_data_dir();
        let log_dir = resolve_log_dir(&data_dir);
        let _ = fs::create_dir_all(&log_dir);
        Self {
            child: None,
            #[cfg(windows)]
            job: None,
            port: 0,
            auth_token: String::new(),
            data_dir,
            log_file: log_dir.join("sidecar.log"),
            mode_label: String::new(),
        }
    }

    pub fn current_endpoint(&self) -> (u16, String) {
        (self.port, self.auth_token.clone())
    }

    pub fn stop(&mut self) {
        if let Some(mut ch) = self.child.take() {
            let _ = ch.kill();
            let _ = ch.wait();
        }
        #[cfg(windows)]
        {
            self.job = None;
        }
    }

    pub fn start(&mut self, resource_dir: Option<&Path>) -> Result<u16, String> {
        self.stop();

        let port = pick_free_loopback_port()?;
        self.port = port;
        let token = generate_csprng_hex_32();
        self.auth_token = token.clone();
        let _ = fs::create_dir_all(&self.data_dir);

        let log_out = OpenOptions::new()
            .create(true)
            .write(true)
            .truncate(true)
            .open(&self.log_file)
            .ok();
        let log_err = log_out.as_ref().and_then(|f| f.try_clone().ok());

        let mut cmd = self.build_launch_command(port, resource_dir)?;
        cmd.env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("AGY2_DATA_DIR", &self.data_dir)
            .env("AGY2_AUTH_TOKEN", &token)
            .env("AGY2_DESKTOP_SHELL", "1")
            .stdin(Stdio::null());

        if let Some(f) = log_out {
            cmd.stdout(Stdio::from(f));
        } else {
            cmd.stdout(Stdio::null());
        }
        if let Some(f) = log_err {
            cmd.stderr(Stdio::from(f));
        } else {
            cmd.stderr(Stdio::null());
        }

        #[cfg(windows)]
        {
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let child = cmd
            .spawn()
            .map_err(|e| format!("无法启动本地量化引擎 ({}): {}", self.mode_label, e))?;

        #[cfg(windows)]
        {
            self.job = win_job::KillOnCloseJob::attach(child.as_raw_handle());
        }

        self.child = Some(child);
        Ok(port)
    }

    pub fn wait_until_ready(&mut self, timeout: Duration) -> Result<(), String> {
        let start = Instant::now();
        while start.elapsed() < timeout {
            if let Some(ch) = self.child.as_mut() {
                if let Ok(Some(status)) = ch.try_wait() {
                    let tail = self.read_log_tail(16);
                    return Err(format!(
                        "量化引擎异常退出 (exit={}):\n{}",
                        status,
                        if tail.is_empty() {
                            "无日志输出，请检查 Python 依赖是否完整。".to_string()
                        } else {
                            tail
                        }
                    ));
                }
            }
            if probe_health(self.port) {
                return Ok(());
            }
            std::thread::sleep(Duration::from_millis(220));
        }
        let tail = self.read_log_tail(16);
        Err(format!(
            "等待本地量化引擎就绪超时 ({}s, port={})。\n{}",
            timeout.as_secs(),
            self.port,
            tail
        ))
    }

    fn read_log_tail(&self, max_lines: usize) -> String {
        match fs::read_to_string(&self.log_file) {
            Ok(txt) => {
                let lines: Vec<&str> = txt.lines().collect();
                let start = lines.len().saturating_sub(max_lines);
                lines[start..].join("\n")
            }
            Err(_) => String::new(),
        }
    }

    fn build_launch_command(
        &mut self,
        port: u16,
        resource_dir: Option<&Path>,
    ) -> Result<Command, String> {
        // Priority 1: Bundled frozen PyInstaller sidecar (standalone NSIS installer)
        if let Some((exe_path, res_root)) = find_bundled_sidecar(resource_dir) {
            self.mode_label = format!("bundled-sidecar ({})", exe_path.display());
            let mut cmd = Command::new(&exe_path);
            cmd.args([
                "--host",
                "127.0.0.1",
                "--port",
                &port.to_string(),
                "--log-level",
                "warning",
            ]);
            let seed_dir = res_root.join("seed_data");
            if seed_dir.is_dir() {
                cmd.env("AGY2_SEED_DIR", &seed_dir);
            }
            let web_dist = res_root.join("web_dist");
            if web_dist.join("index.html").is_file() {
                cmd.env("AGY2_WEB_DIST_DIR", &web_dist);
            }
            if let Some(parent) = exe_path.parent() {
                cmd.current_dir(parent);
            }
            return Ok(cmd);
        }

        // Priority 2: Workspace / portable Python source execution
        let repo_root = find_workspace_root().ok_or_else(|| {
            "未找到内置量化引擎 (agy2-engine.exe)，且未在父目录检测到 AGY2_FundAdvisory/api_server.py。".to_string()
        })?;
        let api_script = repo_root.join("AGY2_FundAdvisory").join("api_server.py");
        let (py_prog, py_prefix_args) = detect_python_launcher()?;
        self.mode_label = format!("python-source ({} {})", py_prog, api_script.display());

        let mut cmd = Command::new(&py_prog);
        for a in py_prefix_args {
            cmd.arg(a);
        }
        cmd.arg(&api_script)
            .args([
                "--host",
                "127.0.0.1",
                "--port",
                &port.to_string(),
                "--log-level",
                "warning",
            ])
            .current_dir(&repo_root);

        let web_dist = repo_root.join("web").join("dist");
        if web_dist.join("index.html").is_file() {
            cmd.env("AGY2_WEB_DIST_DIR", &web_dist);
        }
        Ok(cmd)
    }
}

impl Drop for SidecarManager {
    fn drop(&mut self) {
        self.stop();
    }
}

fn find_bundled_sidecar(resource_dir: Option<&Path>) -> Option<(PathBuf, PathBuf)> {
    let mut roots: Vec<PathBuf> = Vec::new();
    if let Some(rd) = resource_dir {
        roots.push(rd.to_path_buf());
        roots.push(rd.join("resources"));
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            roots.push(dir.to_path_buf());
            roots.push(dir.join("resources"));
        }
    }

    let rel_candidates = [
        PathBuf::from("sidecar").join("agy2-engine").join("agy2-engine.exe"),
        PathBuf::from("sidecar").join("agy2-engine.exe"),
        PathBuf::from("sidecar").join("agy2-engine").join("agy2-engine"),
    ];

    for root in roots {
        for rel in &rel_candidates {
            let cand = root.join(rel);
            if cand.is_file() {
                return Some((cand, root));
            }
        }
    }
    None
}

fn find_workspace_root() -> Option<PathBuf> {
    let mut seeds: Vec<PathBuf> = Vec::new();
    if let Ok(cwd) = env::current_dir() {
        seeds.push(cwd);
    }
    if let Ok(exe) = env::current_exe() {
        if let Some(parent) = exe.parent() {
            seeds.push(parent.to_path_buf());
        }
    }
    for start in seeds {
        let mut cur = Some(start.as_path());
        for _ in 0..8 {
            if let Some(p) = cur {
                if p.join("AGY2_FundAdvisory").join("api_server.py").is_file() {
                    return Some(p.to_path_buf());
                }
                cur = p.parent();
            } else {
                break;
            }
        }
    }
    None
}

fn detect_python_launcher() -> Result<(String, Vec<&'static str>), String> {
    if let Ok(custom) = env::var("AGY2_PYTHON_BIN") {
        let trimmed = custom.trim();
        if !trimmed.is_empty() {
            return Ok((trimmed.to_string(), vec![]));
        }
    }

    #[cfg(windows)]
    let candidates: &[(&str, &[&str])] = &[
        ("py", &["-3"]),
        ("python", &[]),
        ("python3", &[]),
    ];
    #[cfg(not(windows))]
    let candidates: &[(&str, &[&str])] = &[("python3", &[]), ("python", &[])];

    for (bin, args) in candidates {
        let mut cmd = Command::new(bin);
        for a in *args {
            cmd.arg(a);
        }
        cmd.arg("--version")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        if let Ok(st) = cmd.status() {
            if st.success() {
                return Ok(((*bin).to_string(), args.to_vec()));
            }
        }
    }
    Err("未在本机检测到可用的 Python 3 运行时，请安装 Python 3.10+ 或使用完整安装包。".to_string())
}

fn resolve_data_dir() -> PathBuf {
    if let Ok(v) = env::var("AGY2_DATA_DIR") {
        let trimmed = v.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    // If running inside a source repo that already has data/, reuse repo data seamlessly
    if let Some(repo) = find_workspace_root() {
        let repo_data = repo.join("data");
        if repo_data.is_dir() {
            return repo_data;
        }
    }
    if let Ok(local_app) = env::var("LOCALAPPDATA") {
        if !local_app.trim().is_empty() {
            return PathBuf::from(local_app)
                .join("AGY2_FundAdvisory")
                .join("data");
        }
    }
    if let Ok(home) = env::var("HOME") {
        return PathBuf::from(home)
            .join(".local")
            .join("share")
            .join("AGY2_FundAdvisory")
            .join("data");
    }
    PathBuf::from("data")
}

fn resolve_log_dir(data_dir: &Path) -> PathBuf {
    data_dir.join("logs")
}

fn pick_free_loopback_port() -> Result<u16, String> {
    if let Ok(listener) = TcpListener::bind("127.0.0.1:18280") {
        if let Ok(addr) = listener.local_addr() {
            return Ok(addr.port());
        }
    }
    let listener = TcpListener::bind("127.0.0.1:0")
        .map_err(|e| format!("无法分配本地回环端口: {}", e))?;
    let addr = listener
        .local_addr()
        .map_err(|e| format!("无法读取已分配端口: {}", e))?;
    Ok(addr.port())
}

pub fn probe_health(port: u16) -> bool {
    if port == 0 {
        return false;
    }
    let addr: SocketAddr = ([127, 0, 0, 1], port).into();
    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(300)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    let req = format!(
        "GET /api/v1/health HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n",
        port
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 256];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
        }
        _ => false,
    }
}
