import { useMemo } from "react";
import { encode } from "uqr";

/** The dark modules of a QR code as one SVG path, one unit per module (uqr's matrix, border included). */
export function qrPath(text: string): { size: number; d: string } {
  const qr = encode(text, { ecc: "M", border: 4 });     // 4 modules of quiet zone: scans off a screen
  let d = "";
  qr.data.forEach((row, y) => row.forEach((dark, x) => { if (dark) d += `M${x} ${y}h1v1h-1z`; }));
  return { size: qr.size, d };
}

/** A QR code of `text`, black on white, for the phone's camera. Drawn here, nothing is sent anywhere. */
export function QrCode({ text, label, size = 184 }: { text: string; label: string; size?: number }) {
  const { size: n, d } = useMemo(() => qrPath(text), [text]);
  return (
    <svg className="qr-code" viewBox={`0 0 ${n} ${n}`} width={size} height={size} role="img" aria-label={label}
      shapeRendering="crispEdges">
      <title>{label}</title>
      <rect width={n} height={n} fill="#fff" />
      <path d={d} fill="#000" />
    </svg>
  );
}
