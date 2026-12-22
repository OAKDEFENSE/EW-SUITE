import { useState } from "react";

interface Props {
  onSubmit: (token: string) => void;
  message?: string | null;
}

/** Asks for the operator or viewer token when the core refuses a request. */
export function TokenPrompt({ onSubmit, message }: Props) {
  const [value, setValue] = useState("");
  return (
    <div className="modal-backdrop" role="presentation">
      <div className="modal modal-narrow token-prompt" role="dialog" aria-label="Sign in">
        <div className="panel-head">
          <h2>Sign in to the EW core</h2>
        </div>
        <form
          className="token-form"
          onSubmit={(e) => {
            e.preventDefault();
            if (value.trim()) onSubmit(value.trim());
          }}
        >
          <p className="dim small">
            This core requires a token. Operators can control the receiver, scenarios, recordings and replay;
            viewers see the picture only.
          </p>
          {message && <div className="warn small">{message}</div>}
          <input
            type="password"
            autoFocus
            value={value}
            onChange={(e) => setValue(e.target.value)}
            placeholder="token"
            aria-label="Access token"
          />
          <button type="submit" disabled={!value.trim()}>
            Sign in
          </button>
        </form>
      </div>
    </div>
  );
}
