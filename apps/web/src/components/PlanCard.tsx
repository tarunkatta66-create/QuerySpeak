import React, { useState } from 'react';
import { Card } from './ui/Card';
import { Button } from './ui/Button';
import { SQLBlock } from './ui/SQLBlock';
import { QueryPlanResponse } from '../services/api';

interface PlanCardProps {
  plan: QueryPlanResponse;
  onConfirm: (confirmText?: string) => Promise<void>;
  onCancel: () => void;
  isConfirming: boolean;
  confirmError: string | null;
}

export const PlanCard: React.FC<PlanCardProps> = ({
  plan,
  onConfirm,
  onCancel,
  isConfirming,
  confirmError,
}) => {
  const [typedConfirm, setTypedConfirm] = useState('');

  const riskBadgeClass =
    plan.risk === 'high'
      ? 'bg-error/15 text-error border border-error/30'
      : plan.risk === 'medium'
      ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400 border border-amber-500/30'
      : 'bg-success/15 text-success border border-success/30';

  const sampleRows = (plan.before_sample || []).slice(0, 5);
  const sampleCols = sampleRows.length > 0 ? Object.keys(sampleRows[0]) : [];
  const canConfirm =
    !isConfirming &&
    (!plan.needs_typed_confirm || typedConfirm === (plan.confirm_phrase || ''));

  return (
    <Card className="p-5 flex flex-col gap-4">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className={`inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-semibold ${riskBadgeClass}`}>
            {plan.kind.toUpperCase()}
          </span>
          {plan.table && (
            <span className="font-mono text-xs font-semibold text-ink">
              {plan.table}
            </span>
          )}
        </div>
        <span className="text-xs text-muted capitalize">{plan.risk} risk</span>
      </div>

      <p className="text-sm text-ink">{plan.summary}</p>

      <SQLBlock code={plan.sql} />

      {plan.affected_rows !== null && (
        <p className="text-xs font-medium text-muted">
          This will affect {plan.affected_rows} row(s).
        </p>
      )}

      {sampleRows.length > 0 && (
        <div className="max-h-40 overflow-auto border border-border rounded-lg">
          <table className="w-full text-xs text-left border-collapse">
            <thead className="bg-background sticky top-0">
              <tr>
                {sampleCols.map((col) => (
                  <th key={col} className="px-2 py-1.5 border-b border-border font-mono">
                    {col}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sampleRows.map((row, idx) => (
                <tr key={idx} className="border-b border-border/40">
                  {sampleCols.map((col) => (
                    <td key={col} className="px-2 py-1 whitespace-nowrap">
                      {row[col] === null || row[col] === undefined ? '' : String(row[col])}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {plan.needs_typed_confirm && (
        <div>
          <input
            type="text"
            value={typedConfirm}
            onChange={(e) => setTypedConfirm(e.target.value)}
            placeholder={`Type "${plan.confirm_phrase}" to confirm`}
            className="w-full px-3 py-2 rounded-xl border border-border bg-background text-ink text-xs focus:outline-none focus-visible:ring-2 focus-visible:ring-accentTeal"
          />
        </div>
      )}

      {confirmError && (
        <p className="text-xs text-error font-medium">{confirmError}</p>
      )}

      <div className="flex justify-end gap-2 pt-1">
        <Button variant="secondary" disabled={isConfirming} onClick={onCancel}>
          Cancel
        </Button>
        <Button
          variant="primary"
          disabled={!canConfirm}
          onClick={() => onConfirm(plan.needs_typed_confirm ? typedConfirm : undefined)}
        >
          {isConfirming ? 'Confirming...' : 'Confirm'}
        </Button>
      </div>
    </Card>
  );
};
