// One implementation of "offer this content as a file download" for every page that exports reports, evidence and logs.

/**
 * Offer a Blob as a file download. The link is attached for the click (some browsers ignore a detached one) and the object URL is
 * released only after a delay, because revoking it at once can cancel the download before the browser has read it.
 */
export const downloadBlob = (name, blob) => {
  const U = URL;                                                           // the URL object that created the link releases it
  const url = U.createObjectURL(blob);
  const a = document.createElement('a'); a.href = url; a.download = name;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => U.revokeObjectURL?.(url), 10000);
};

/** Offer text (or any Blob part) as a file download. */
export const downloadText = (name, body, type) => downloadBlob(name, new Blob([body], { type }));

/** Offer an object as pretty-printed JSON. */
export const downloadJson = (name, obj) => downloadText(name, JSON.stringify(obj, null, 2), 'application/json');

/** Offer a backend PDF report (`{ pdf_base64, filename }`) as a download. */
export const downloadPdfReport = (out, fallbackName) => {
  const bin = atob(out.pdf_base64); const u = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) u[i] = bin.charCodeAt(i);
  downloadText(out.filename || fallbackName, u, 'application/pdf');
};
