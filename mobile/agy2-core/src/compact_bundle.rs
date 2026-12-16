use flate2::read::GzDecoder;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::io::Read;
use std::path::Path;
use tar::Archive;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FundMeta {
    pub code: String,
    pub name: String,
    #[serde(default)]
    pub bucket_10: String,
    #[serde(default)]
    pub bucket_label: String,
    #[serde(default = "default_asset_class")]
    pub asset_class: String,
    #[serde(default)]
    pub is_index_eligible: bool,
    #[serde(default = "default_fee")]
    pub est_total_operating_fee: f64,
    #[serde(default = "default_limit")]
    pub daily_limit_amount: f64,
    #[serde(default = "default_purchase_status")]
    pub purchase_status: String,
    #[serde(default)]
    pub real_scale_yi: Option<f64>,
}

fn default_asset_class() -> String {
    "equity".to_string()
}
fn default_fee() -> f64 {
    0.6
}
fn default_limit() -> f64 {
    1e10
}
fn default_purchase_status() -> String {
    "开放申购".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct IndexSnapshot {
    pub name: String,
    pub point: Option<f64>,
    pub change_pct: Option<f64>,
    #[serde(default)]
    pub is_fallback: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct MacroSnapshot {
    #[serde(default)]
    pub macro_date: String,
    pub cn_yield_10y: Option<f64>,
    pub us_yield_10y: Option<f64>,
    pub cn_us_spread_bp: Option<f64>,
    pub hs300_pe_ttm: Option<f64>,
    pub hs300_close: Option<f64>,
    pub erp_pct: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BundleMeta {
    pub schema_version: String,
    pub dtype: String,
    pub layout: String,
    pub n_dates: usize,
    pub n_funds: usize,
    pub start_date: String,
    pub end_date: String,
    pub dates: Vec<String>,
    pub funds: Vec<FundMeta>,
    #[serde(default)]
    pub indices: HashMap<String, IndexSnapshot>,
    #[serde(default)]
    pub macro_snapshot: Option<MacroSnapshot>,
    #[serde(default)]
    pub macro_credit: Option<serde_json::Value>,
    #[serde(default)]
    pub paper_trading: Option<serde_json::Value>,
    #[serde(default)]
    pub trade_calendar: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct CompactLakehouse {
    pub meta: BundleMeta,
    /// Row-major [n_dates * n_funds] IEEE-754 f32 adjusted NAVs (NaN allowed for pre-inception dates)
    pub nav_f32: Vec<f32>,
    pub code_to_idx: HashMap<String, usize>,
    pub sha256_hex: String,
}

impl CompactLakehouse {
    pub fn from_tar_gz_bytes(raw: &[u8]) -> Result<Self, String> {
        let mut hasher = Sha256::new();
        hasher.update(raw);
        let sha256_hex = format!("{:x}", hasher.finalize());

        let gz = GzDecoder::new(raw);
        let mut archive = Archive::new(gz);

        let mut meta_json: Option<String> = None;
        let mut nav_bytes: Option<Vec<u8>> = None;

        let entries = archive
            .entries()
            .map_err(|e| format!("Failed to read compact tar.gz entries: {e}"))?;

        for entry_res in entries {
            let mut entry = entry_res.map_err(|e| format!("Corrupt tar entry: {e}"))?;
            let path = entry
                .path()
                .map_err(|e| format!("Invalid tar path: {e}"))?
                .to_string_lossy()
                .to_string();
            let file_name = Path::new(&path)
                .file_name()
                .and_then(|s| s.to_str())
                .unwrap_or("");
            if file_name == "bundle_meta.json" {
                let mut s = String::new();
                entry
                    .read_to_string(&mut s)
                    .map_err(|e| format!("Failed to read bundle_meta.json: {e}"))?;
                meta_json = Some(s);
            } else if file_name == "nav_f32.bin" {
                let mut buf = Vec::new();
                entry
                    .read_to_end(&mut buf)
                    .map_err(|e| format!("Failed to read nav_f32.bin: {e}"))?;
                nav_bytes = Some(buf);
            }
        }

        let meta_str = meta_json.ok_or_else(|| "Missing bundle_meta.json in archive".to_string())?;
        let nav_raw = nav_bytes.ok_or_else(|| "Missing nav_f32.bin in archive".to_string())?;

        let meta: BundleMeta = serde_json::from_str(&meta_str)
            .map_err(|e| format!("Invalid bundle_meta.json schema: {e}"))?;

        let expected_elems = meta
            .n_dates
            .checked_mul(meta.n_funds)
            .ok_or_else(|| "Matrix dimension overflow".to_string())?;
        let expected_bytes = expected_elems
            .checked_mul(4)
            .ok_or_else(|| "Matrix byte size overflow".to_string())?;

        if nav_raw.len() != expected_bytes {
            return Err(format!(
                "nav_f32.bin size mismatch: got {} bytes, expected {} ({}x{})",
                nav_raw.len(),
                expected_bytes,
                meta.n_dates,
                meta.n_funds
            ));
        }

        let mut nav_f32 = Vec::with_capacity(expected_elems);
        for chunk in nav_raw.chunks_exact(4) {
            nav_f32.push(f32::from_le_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]));
        }

        let mut code_to_idx = HashMap::with_capacity(meta.funds.len());
        for (i, f) in meta.funds.iter().enumerate() {
            code_to_idx.insert(f.code.clone(), i);
        }

        Ok(Self {
            meta,
            nav_f32,
            code_to_idx,
            sha256_hex,
        })
    }

    pub fn from_tar_gz_path(path: &Path) -> Result<Self, String> {
        let bytes = std::fs::read(path)
            .map_err(|e| format!("Failed to read compact bundle {}: {e}", path.display()))?;
        Self::from_tar_gz_bytes(&bytes)
    }

    #[inline]
    pub fn nav_at(&self, date_idx: usize, fund_idx: usize) -> f32 {
        let pos = date_idx * self.meta.n_funds + fund_idx;
        self.nav_f32.get(pos).copied().unwrap_or(f32::NAN)
    }

    /// Extract full valid (date_idx, nav) series for a fund index
    pub fn fund_valid_series(&self, fund_idx: usize) -> Vec<(usize, f64)> {
        self.fund_valid_series_up_to(fund_idx, self.meta.n_dates.saturating_sub(1))
    }

    /// Extract valid (date_idx, nav) series strictly up to and including `max_date_idx` (zero future leakage)
    pub fn fund_valid_series_up_to(&self, fund_idx: usize, max_date_idx: usize) -> Vec<(usize, f64)> {
        let end = (max_date_idx + 1).min(self.meta.n_dates);
        let mut out = Vec::with_capacity(end);
        let n_funds = self.meta.n_funds;
        for d in 0..end {
            let v = self.nav_f32[d * n_funds + fund_idx];
            if v.is_finite() && v > 0.0 {
                out.push((d, v as f64));
            }
        }
        out
    }

    pub fn latest_nav_and_chg(&self, fund_idx: usize) -> (f64, f64, String) {
        let n_funds = self.meta.n_funds;
        let mut last: Option<(usize, f64)> = None;
        let mut prev: Option<f64> = None;
        for d in (0..self.meta.n_dates).rev() {
            let v = self.nav_f32[d * n_funds + fund_idx];
            if v.is_finite() && v > 0.0 {
                if last.is_none() {
                    last = Some((d, v as f64));
                } else {
                    prev = Some(v as f64);
                    break;
                }
            }
        }
        if let Some((d_idx, nav)) = last {
            let chg = match prev {
                Some(p) if p > 0.0 => (nav / p - 1.0) * 100.0,
                _ => 0.0,
            };
            let dt = self.meta.dates.get(d_idx).cloned().unwrap_or_default();
            (nav, chg, dt)
        } else {
            (1.0, 0.0, self.meta.end_date.clone())
        }
    }

    pub fn bucket_counts(&self) -> HashMap<String, usize> {
        let mut m = HashMap::new();
        for f in &self.meta.funds {
            *m.entry(f.bucket_10.clone()).or_insert(0) += 1;
        }
        m
    }
}
