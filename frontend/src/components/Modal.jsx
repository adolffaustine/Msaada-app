import React, { useState, useEffect, useRef } from 'react';

// In-page modal (prompt/confirm are blocked inside some embeds). Renders inline.
export default function Modal({ open, title, message, input, okText = 'OK', cancelText = 'Cancel', onClose }) {
  const [val, setVal] = useState(input || '');
  const ref = useRef(null);
  useEffect(() => { if (open) { setVal(input || ''); setTimeout(() => ref.current && ref.current.focus(), 50); } }, [open, input]);
  if (!open) return null;
  return (
    <div className="modal-overlay" onClick={(e) => { if (e.target.classList.contains('modal-overlay')) onClose(null); }}>
      <div className="modal-box">
        {title && <div className="modal-title">{title}</div>}
        {message && <div className="modal-msg">{message}</div>}
        {input !== undefined && (
          <input ref={ref} className="modal-input" value={val} onChange={(e) => setVal(e.target.value)}
            onKeyDown={(e) => { if (e.key === 'Enter') onClose(val); if (e.key === 'Escape') onClose(null); }} />
        )}
        <div className="modal-btns">
          <button className="pill" onClick={() => onClose(null)}>{cancelText}</button>
          <button className="pill primary" onClick={() => onClose(input !== undefined ? val : true)}>{okText}</button>
        </div>
      </div>
    </div>
  );
}