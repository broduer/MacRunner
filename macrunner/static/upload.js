/* ---------- Shared resumable upload transport ---------- */

function uploadError(message, code = "upload_failed", status = 0, uploaded = null) {
  const error = new Error(message);
  error.code = code;
  error.status = status;
  if (uploaded !== null) error.uploaded = uploaded;
  return error;
}

export function createUploadTransport({ api, sleep }) {
  function sendUploadChunk(sessionId, relativePath, file, offset, end, total, onLoaded, signal) {
    return new Promise((resolve, reject) => {
      if (signal?.aborted) {
        reject(uploadError("The upload was canceled.", "upload_canceled"));
        return;
      }
      const xhr = new XMLHttpRequest();
      const params = new URLSearchParams();
      if (relativePath) params.set("path", relativePath);
      params.set("offset", String(offset));
      params.set("total", String(total));
      xhr.open("PUT", `/api/install/upload/${sessionId}?${params.toString()}`, true);
      xhr.setRequestHeader("Content-Type", "application/octet-stream");
      if (total > 0) xhr.setRequestHeader("Content-Range", `bytes ${offset}-${end - 1}/${total}`);
      const abortXhr = () => {
        try { xhr.abort(); } catch { /* ignore */ }
      };
      const cleanup = () => {
        if (signal) signal.removeEventListener("abort", abortXhr);
      };
      if (signal) signal.addEventListener("abort", abortXhr, { once: true });
      xhr.upload.onprogress = (event) => {
        if (event.lengthComputable) onLoaded(event.loaded);
      };
      xhr.onload = () => {
        cleanup();
        let data = null;
        try { data = JSON.parse(xhr.responseText); } catch { data = null; }
        if (xhr.status >= 200 && xhr.status < 300) {
          onLoaded(Math.max(0, end - offset));
          resolve(data || {});
        } else {
          reject(uploadError(
            data?.error?.message || `Upload failed (HTTP ${xhr.status}).`,
            data?.error?.code || "upload_failed",
            xhr.status,
            typeof data?.uploaded === "number" ? data.uploaded : data?.error?.uploaded,
          ));
        }
      };
      xhr.onerror = () => {
        cleanup();
        reject(uploadError("The upload connection dropped. Trying to resume…", "network"));
      };
      xhr.onabort = () => {
        cleanup();
        reject(uploadError("The upload was canceled.", "upload_canceled"));
      };
      xhr.send(total === 0 ? new Blob([]) : file.slice(offset, end));
    });
  }

  async function uploadResumable(sessionId, relativePath, file, { fileKey, total = file.size, chunkSize = 2 * 1024 * 1024, signal = null, onProgress = () => {} } = {}) {
    const size = Math.max(0, Number(total) || 0);
    const chunkBytes = Math.max(64 * 1024, Number(chunkSize) || 2 * 1024 * 1024);
    const canceled = () => uploadError("The upload was canceled.", "upload_canceled");
    const isCanceled = () => Boolean(signal?.aborted);
    let offset = 0;
    let attempts = 0;
    if (size === 0) {
      await sendUploadChunk(sessionId, relativePath, file, 0, 0, 0, () => {}, signal);
      onProgress(0);
      return { ok: true, uploaded: 0, complete: true };
    }
    while (offset < size) {
      if (isCanceled()) throw canceled();
      const end = Math.min(size, offset + chunkBytes);
      try {
        const result = await sendUploadChunk(sessionId, relativePath, file, offset, end, size, (loaded) => onProgress(offset + loaded), signal);
        const next = Number(result?.uploaded);
        offset = Number.isFinite(next) ? Math.max(offset, Math.min(size, next)) : end;
        attempts = 0;
        onProgress(offset);
        if (result?.complete) offset = size;
      } catch (error) {
        if (error.code === "upload_canceled") throw error;
        const resumable = ["network", "upload_offset_mismatch", "upload_incomplete"].includes(error.code);
        if (!resumable) throw error;
        attempts += 1;
        if (attempts > 5) {
          throw uploadError("The upload could not be resumed. Check that MacRunner is still running, then try again.", "upload_resume_failed");
        }
        await sleep(Math.min(4000, 400 * attempts));
        if (isCanceled()) throw canceled();
        try {
          const query = relativePath ? `?path=${encodeURIComponent(relativePath)}` : "";
          const data = await api(`/api/install/upload/${sessionId}${query}`);
          if (isCanceled()) throw canceled();
          const info = data.files?.[fileKey];
          if (info?.complete) {
            offset = size;
            onProgress(size);
            break;
          }
          const serverOffset = Number(info?.uploaded);
          if (Number.isFinite(serverOffset) && serverOffset >= 0 && serverOffset <= size) offset = serverOffset;
          onProgress(offset);
        } catch (statusError) {
          if (["upload_not_found", "upload_canceled"].includes(statusError.code)) throw statusError;
        }
      }
    }
    return { ok: true, uploaded: offset, complete: true };
  }

  return { uploadError, uploadResumable };
}
