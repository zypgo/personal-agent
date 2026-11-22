// Reading a chosen file's duration works on HTTP too; it never requests a microphone or plays it.
// 读取所选文件的时长，在 HTTP 下也能用；它从不请求麦克风，也不播放它。

/**
 * Resolve to seconds, or undefined when this browser cannot read the file's metadata in time.
 *
 * 解析成秒数，如果浏览器没能及时读出文件的元数据，则为 undefined。
 */
export function audioDuration(file, {
  timeoutMs = 3000,
  Audio: AudioClass = globalThis.Audio,
  URL: urls = globalThis.URL,
  setTimeout: schedule = globalThis.setTimeout,
  clearTimeout: cancel = globalThis.clearTimeout,
} = {}) {
  return new Promise((resolve) => {
    let audio;
    let objectUrl;
    let timer;
    let settled = false;
    const safely = (action) => { try { action(); } catch { /* Cleanup must still reach the URL. / 清理仍然必须走到那个 URL。 */ } };
    const finish = (seconds) => {
      if (settled) return;
      settled = true;
      if (timer !== undefined) safely(() => cancel(timer));
      if (audio) {
        safely(() => audio.removeEventListener("loadedmetadata", metadata));
        safely(() => audio.removeEventListener("durationchange", metadata));
        safely(() => audio.removeEventListener("error", failed));
        safely(() => audio.removeEventListener("abort", failed));
        // Drop the decoder's reference before revoking the URL, including on timeout/error.
        // 撤销 URL 之前，先丢掉解码器的引用，超时或出错时也一样。
        safely(() => { audio.removeAttribute("src"); audio.load(); });
      }
      if (objectUrl !== undefined) safely(() => urls.revokeObjectURL(objectUrl));
      resolve(seconds);
    };
    const metadata = () => {
      const seconds = audio.duration;
      if (Number.isFinite(seconds) && seconds > 0) finish(seconds);
    };
    const failed = () => finish(undefined);
    try {
      audio = new AudioClass();
      audio.preload = "metadata";
      audio.autoplay = false;
      audio.addEventListener("loadedmetadata", metadata);
      audio.addEventListener("durationchange", metadata);
      audio.addEventListener("error", failed);
      audio.addEventListener("abort", failed);
      objectUrl = urls.createObjectURL(file);
      timer = schedule(failed, Number.isFinite(timeoutMs) && timeoutMs >= 0 ? timeoutMs : 3000);
      audio.src = objectUrl;
      if (!settled) audio.load();
    } catch {
      failed();
    }
  });
}
