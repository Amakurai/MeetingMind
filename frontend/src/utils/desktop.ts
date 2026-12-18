import type { HealthInfo } from '../types';

export interface DesktopActionResult {
  ok: boolean;
  cancelled?: boolean;
  path?: string;
  error?: string;
}

export interface DesktopAppInfo {
  version: string;
  frozen: boolean;
  data_dir: string;
  uploads_dir: string;
  logs_dir: string;
  port: number;
  db_size_bytes: number;
}

export interface PyWebViewApi {
  save_text_file?: (filename: string, content: string) => Promise<DesktopActionResult>;
  save_url_file?: (url: string, filename: string) => Promise<DesktopActionResult>;
  open_data_dir?: () => Promise<DesktopActionResult>;
  backup_database?: () => Promise<DesktopActionResult>;
  get_app_info?: () => Promise<DesktopAppInfo>;
}

declare global {
  interface Window {
    pywebview?: {
      api?: PyWebViewApi;
    };
  }
}

export function getPyWebViewApi(): PyWebViewApi | null {
  if (typeof window === 'undefined') return null;
  return window.pywebview?.api ?? null;
}

export function hasDesktopBridge(): boolean {
  const bridge = getPyWebViewApi();
  return Boolean(
    bridge &&
      (typeof bridge.save_text_file === 'function' ||
        typeof bridge.save_url_file === 'function' ||
        typeof bridge.open_data_dir === 'function')
  );
}

export function isDesktopEnvironment(health?: HealthInfo | null): boolean {
  return hasDesktopBridge() || Boolean(health?.desktop_mode);
}

function triggerBrowserBlobDownload(filename: string, blob: Blob) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => {
    URL.revokeObjectURL(url);
  }, 5000);
}

/**
 * Save text content via native pywebview Save As dialog when available,
 * falling back cleanly to a Blob download with delayed URL revocation.
 */
export async function saveTextFile(
  filename: string,
  content: string,
  mime = 'text/plain;charset=utf-8'
): Promise<DesktopActionResult> {
  const bridge = getPyWebViewApi();
  if (bridge?.save_text_file) {
    try {
      const res = await bridge.save_text_file(filename, content);
      return res || { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message || '保存文件失败' };
    }
  }

  try {
    const blob = new Blob([content], { type: mime });
    triggerBrowserBlobDownload(filename, blob);
    return { ok: true };
  } catch (err) {
    return { ok: false, error: (err as Error).message || '浏览器下载失败' };
  }
}

/**
 * Download a file from a local backend API URL via native pywebview Save As dialog
 * when available, falling back to browser download.
 */
export async function downloadFromUrl(
  url: string,
  filename: string
): Promise<DesktopActionResult> {
  const bridge = getPyWebViewApi();
  if (bridge?.save_url_file) {
    try {
      const res = await bridge.save_url_file(url, filename);
      return res || { ok: true };
    } catch (err) {
      return { ok: false, error: (err as Error).message || '下载文件失败' };
    }
  }

  try {
    const response = await fetch(url);
    if (!response.ok) {
      const detail = await response.text().catch(() => '');
      return { ok: false, error: detail.slice(0, 160) || `下载失败 (${response.status})` };
    }
    const blob = await response.blob();
    triggerBrowserBlobDownload(filename, blob);
    return { ok: true };
  } catch (err) {
    return { ok: false, error: (err as Error).message || '下载文件失败' };
  }
}

export async function openDataDirectory(): Promise<DesktopActionResult> {
  const bridge = getPyWebViewApi();
  if (!bridge?.open_data_dir) {
    return { ok: false, error: '当前运行在普通浏览器模式，无法直接打开本地文件夹' };
  }
  try {
    return (await bridge.open_data_dir()) || { ok: true };
  } catch (err) {
    return { ok: false, error: (err as Error).message || '打开数据目录失败' };
  }
}

export async function backupDatabase(): Promise<DesktopActionResult> {
  const bridge = getPyWebViewApi();
  if (!bridge?.backup_database) {
    return { ok: false, error: '当前运行在普通浏览器模式，请使用桌面客户端执行数据库备份' };
  }
  try {
    return (await bridge.backup_database()) || { ok: true };
  } catch (err) {
    return { ok: false, error: (err as Error).message || '备份数据库失败' };
  }
}

export async function getDesktopAppInfo(): Promise<DesktopAppInfo | null> {
  const bridge = getPyWebViewApi();
  if (!bridge?.get_app_info) return null;
  try {
    return await bridge.get_app_info();
  } catch {
    return null;
  }
}

/**
 * Copy text to clipboard with execCommand fallback for WebView / unfocused contexts.
 */
export async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // fall through to textarea fallback
    }
  }

  try {
    const textarea = document.createElement('textarea');
    textarea.value = text;
    textarea.setAttribute('readonly', '');
    textarea.style.position = 'fixed';
    textarea.style.left = '-9999px';
    textarea.style.top = '0';
    document.body.appendChild(textarea);
    textarea.select();
    textarea.setSelectionRange(0, textarea.value.length);
    const copied = document.execCommand('copy');
    document.body.removeChild(textarea);
    return copied;
  } catch {
    return false;
  }
}

export function formatBytes(bytes?: number | null): string {
  if (bytes == null || Number.isNaN(bytes) || bytes < 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}
