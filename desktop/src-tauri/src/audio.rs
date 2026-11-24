// Захват микрофона (cpal/WASAPI) → моно → 16 кГц → i16 (pcm_s16le для Soniox).
// Микрофон открывается только на время диктовки (индикатор микрофона в Windows
// не горит постоянно). cpal::Stream не Send — живёт на своём потоке до stop().
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use cpal::{FromSample, Sample, SizedSample};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::Arc;
use tokio::sync::mpsc::UnboundedSender;

pub const TARGET_RATE: u32 = 16_000;

pub struct Capture {
    stop: std::sync::mpsc::Sender<()>,
    pub rate: u32,
    pub device: String,
}

impl Capture {
    pub fn stop(self) {
        let _ = self.stop.send(());
    }
}

/// Ресемплинг до 16 кГц с антиалиасингом: FIR нижних частот (windowed-sinc, окно Блэкмана,
/// срез 0.44 × выходной частоты) на входной частоте, затем выходные отсчёты — линейная
/// интерполяция между отфильтрованными. До 0.7.4 было среднее по окну (box): шипящие и шум
/// выше 8 кГц заворачивались в полосу речи. На tests/eval_dictation.py правильный ресемплинг
/// дал WER 3.3% → 2.6% (clean). ~127 умножений на входной отсчёт — доли процента CPU.
struct Downsampler {
    /// входных отсчётов на один выходной
    step: f64,
    taps: Vec<f32>,
    /// последние taps.len() входных отсчётов, записанные дважды: окно всегда сплошной срез
    hist: Vec<f32>,
    pos: usize,
    /// позиция следующего выходного отсчёта, во входных отсчётах
    next: f64,
    /// индекс текущего входного отсчёта
    n: u64,
    /// отфильтрованный предыдущий входной отсчёт
    prev: f32,
}

const FIR_TAPS: usize = 127;

impl Downsampler {
    fn new(in_rate: u32, out_rate: u32) -> Self {
        let step = in_rate as f64 / out_rate as f64;
        let taps = if step <= 1.0 { vec![1.0] } else { lowpass(0.44 * out_rate as f64 / in_rate as f64, FIR_TAPS) };
        let len = taps.len();
        Self { step, taps, hist: vec![0.0; 2 * len], pos: 0, next: 0.0, n: 0, prev: 0.0 }
    }

    fn push(&mut self, x: f32, out: &mut Vec<i16>) {
        let len = self.taps.len();
        self.hist[self.pos] = x;
        self.hist[self.pos + len] = x;
        self.pos = (self.pos + 1) % len;
        // hist[pos..pos+len] — от старого к новому; taps симметричны, порядок не важен
        let y: f32 = self.hist[self.pos..self.pos + len].iter().zip(&self.taps).map(|(a, b)| a * b).sum();
        let n = self.n as f64;
        while self.next <= n {
            let frac = (self.next - (n - 1.0)) as f32;
            let v = (self.prev + (y - self.prev) * frac).clamp(-1.0, 1.0);
            out.push((v * 32767.0) as i16);
            self.next += self.step;
        }
        self.prev = y;
        self.n += 1;
    }
}

/// Windowed-sinc (Блэкман) с единичным усилением на нуле; `fc` — срез в долях входной частоты.
fn lowpass(fc: f64, n: usize) -> Vec<f32> {
    let m = (n - 1) as f64;
    let mut h: Vec<f64> = (0..n)
        .map(|i| {
            let t = i as f64 - m / 2.0;
            let sinc = if t == 0.0 { 2.0 * fc } else { (2.0 * std::f64::consts::PI * fc * t).sin() / (std::f64::consts::PI * t) };
            let w = 0.42 - 0.5 * (2.0 * std::f64::consts::PI * i as f64 / m).cos()
                + 0.08 * (4.0 * std::f64::consts::PI * i as f64 / m).cos();
            sinc * w
        })
        .collect();
    let sum: f64 = h.iter().sum();
    h.iter_mut().for_each(|v| *v /= sum);
    h.into_iter().map(|v| v as f32).collect()
}

pub fn list_devices() -> Vec<String> {
    cpal::default_host()
        .input_devices()
        .map(|it| it.filter_map(|d| d.name().ok()).collect())
        .unwrap_or_default()
}

fn pick_device(name: Option<&str>) -> Option<cpal::Device> {
    let host = cpal::default_host();
    if let Some(name) = name {
        if let Ok(mut it) = host.input_devices() {
            if let Some(d) = it.find(|d| d.name().map(|n| n == name).unwrap_or(false)) {
                return Some(d);
            }
        }
        crate::log!("[audio] mic '{name}' not found, using default");
    }
    host.default_input_device()
}

fn build<T>(
    device: &cpal::Device,
    config: &cpal::StreamConfig,
    out_rate: u32,
    tx: UnboundedSender<Vec<i16>>,
    level: Arc<AtomicU32>,
    got: Arc<AtomicBool>,
) -> Result<cpal::Stream, String>
where
    T: SizedSample,
    f32: FromSample<T>,
{
    let channels = config.channels as usize;
    let mut ds = Downsampler::new(config.sample_rate.0, out_rate);
    device
        .build_input_stream(
            config,
            move |data: &[T], _: &cpal::InputCallbackInfo| {
                let mut out = Vec::with_capacity(data.len() / channels.max(1) / 2 + 1);
                let mut sq = 0f32;
                for frame in data.chunks(channels.max(1)) {
                    let mono = frame.iter().map(|s| f32::from_sample(*s)).sum::<f32>() / frame.len() as f32;
                    sq += mono * mono;
                    ds.push(mono, &mut out);
                }
                let frames = (data.len() / channels.max(1)).max(1);
                level.store((sq / frames as f32).sqrt().to_bits(), Ordering::Relaxed);
                if !out.is_empty() {
                    got.store(true, Ordering::Relaxed);
                    let _ = tx.send(out);
                }
            },
            |e| crate::log!("[audio] stream error: {e}"),
            None,
        )
        .map_err(|e| e.to_string())
}

type Pick = Box<dyn FnOnce() -> Result<(cpal::Device, cpal::SupportedStreamConfig), String> + Send>;

/// Открывает поток (микрофон или loopback) и шлёт куски PCM 16 кГц в `tx`.
/// Когда Capture остановлен, поток дропается вместе с `tx` — получатель видит конец аудио.
fn open(pick: Pick, tx: UnboundedSender<Vec<i16>>, level: Arc<AtomicU32>, got: Arc<AtomicBool>) -> Result<Capture, String> {
    let (stop_tx, stop_rx) = std::sync::mpsc::channel::<()>();
    let (ready_tx, ready_rx) = std::sync::mpsc::channel::<Result<(u32, String), String>>();
    std::thread::Builder::new()
        .name("skriptly-audio".into())
        .spawn(move || {
            let res = (|| {
                let (device, supported) = pick()?;
                let name = device.name().unwrap_or_default();
                let format = supported.sample_format();
                let config: cpal::StreamConfig = supported.into();
                let out_rate = TARGET_RATE.min(config.sample_rate.0);
                let stream = match format {
                    cpal::SampleFormat::F32 => build::<f32>(&device, &config, out_rate, tx, level, got),
                    cpal::SampleFormat::I16 => build::<i16>(&device, &config, out_rate, tx, level, got),
                    cpal::SampleFormat::U16 => build::<u16>(&device, &config, out_rate, tx, level, got),
                    cpal::SampleFormat::I32 => build::<i32>(&device, &config, out_rate, tx, level, got),
                    f => Err(format!("unsupported sample format {f:?}")),
                }?;
                stream.play().map_err(|e| e.to_string())?;
                Ok::<_, String>((stream, out_rate, name))
            })();
            match res {
                Ok((stream, rate, name)) => {
                    let _ = ready_tx.send(Ok((rate, name)));
                    let _ = stop_rx.recv();
                    drop(stream);
                }
                Err(e) => {
                    let _ = ready_tx.send(Err(e));
                }
            }
        })
        .map_err(|e| e.to_string())?;
    let (rate, device) = ready_rx
        .recv_timeout(std::time::Duration::from_secs(5))
        .map_err(|_| "audio device didn't start".to_string())??;
    Ok(Capture { stop: stop_tx, rate, device })
}

/// Микрофон (выбранный в настройках или системный по умолчанию).
pub fn start(
    mic: Option<String>,
    tx: UnboundedSender<Vec<i16>>,
    level: Arc<AtomicU32>,
    got: Arc<AtomicBool>,
) -> Result<Capture, String> {
    open(
        Box::new(move || {
            let device = pick_device(mic.as_deref()).ok_or("no microphone found")?;
            let cfg = device.default_input_config().map_err(|e| e.to_string())?;
            Ok((device, cfg))
        }),
        tx,
        level,
        got,
    )
}

/// Звук компьютера (всё, что играет в колонки/наушники по умолчанию): WASAPI loopback —
/// input-поток на устройстве вывода. Пока ничего не играет, данных нет вовсе —
/// тишину досыпает микшер записи (recorder.rs).
#[cfg(windows)]
pub fn start_loopback(tx: UnboundedSender<Vec<i16>>, level: Arc<AtomicU32>) -> Result<Capture, String> {
    open(
        Box::new(|| {
            let device = cpal::default_host().default_output_device().ok_or("no output device")?;
            let cfg = device.default_output_config().map_err(|e| e.to_string())?;
            Ok((device, cfg))
        }),
        tx,
        level,
        Arc::new(AtomicBool::new(false)),
    )
}

/// macOS: звук системы только через ScreenCaptureKit (platform/mac) — пока не реализовано.
#[cfg(not(windows))]
pub fn start_loopback(_tx: UnboundedSender<Vec<i16>>, _level: Arc<AtomicU32>) -> Result<Capture, String> {
    Err("Recording the computer's sound is not available on this system yet".into())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn downsampler_keeps_duration_and_level() {
        for in_rate in [16_000u32, 44_100, 48_000] {
            let mut ds = Downsampler::new(in_rate, TARGET_RATE);
            let mut out = Vec::new();
            // 1 с синуса 440 Гц с амплитудой 0.5
            for i in 0..in_rate {
                let x = 0.5 * (2.0 * std::f32::consts::PI * 440.0 * i as f32 / in_rate as f32).sin();
                ds.push(x, &mut out);
            }
            assert!((out.len() as i64 - 16_000).abs() <= 2, "{in_rate}: {} samples", out.len());
            let peak = out.iter().map(|s| s.unsigned_abs()).max().unwrap();
            assert!(peak > 14_000 && peak < 17_000, "{in_rate}: peak {peak}");
        }
    }

    /// 10 кГц выше полосы 16-кГц потока: без антиалиасинга он заворачивается в 6 кГц —
    /// в самую середину речи. Фильтр должен его почти полностью убрать.
    #[test]
    fn downsampler_rejects_aliasing() {
        for in_rate in [44_100u32, 48_000] {
            let mut ds = Downsampler::new(in_rate, TARGET_RATE);
            let mut out = Vec::new();
            for i in 0..in_rate {
                let x = 0.5 * (2.0 * std::f32::consts::PI * 10_000.0 * i as f32 / in_rate as f32).sin();
                ds.push(x, &mut out);
            }
            let tail = &out[1000..]; // без переходного процесса фильтра
            let rms = (tail.iter().map(|&s| (s as f64).powi(2)).sum::<f64>() / tail.len() as f64).sqrt();
            assert!(rms < 0.01 * 16_383.0, "{in_rate}: alias rms {rms:.0}");
        }
    }
}
