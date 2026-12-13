import React, { useState, useRef } from 'react';
import { Button } from './ui/Button';
import {
  previewDataset,
  importDataset,
  DatasetPreviewTable,
} from '../services/api';

interface ImportDataModalProps {
  isOpen: boolean;
  onClose: () => void;
  onImported: (count: number) => void;
}

interface EditableTable {
  source_name: string;
  table_name: string;
  row_count: number;
  columns: Array<{ name: string; type: string; nulls: number }>;
  sample_rows: Array<Record<string, unknown>>;
  warnings: string[];
}

const MAX_FILE_BYTES = 4 * 1024 * 1024;
const TYPE_OPTIONS = ['text', 'boolean', 'integer', 'bigint', 'numeric', 'date', 'timestamp'];

export const ImportDataModal: React.FC<ImportDataModalProps> = ({
  isOpen,
  onClose,
  onImported,
}) => {
  const [activeTab, setActiveTab] = useState<'file' | 'text'>('file');
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [pastedText, setPastedText] = useState('');
  const [isDragging, setIsDragging] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [previewTables, setPreviewTables] = useState<EditableTable[] | null>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  if (!isOpen) return null;

  const resetModal = () => {
    setSelectedFile(null);
    setPastedText('');
    setIsDragging(false);
    setIsLoading(false);
    setErrorMsg(null);
    setPreviewTables(null);
  };

  const handleClose = () => {
    resetModal();
    onClose();
  };

  const extractDetail = (err: any): string => {
    const detail = err?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    return 'Request failed. Please check your input and try again.';
  };

  const runPreview = async (formData: FormData) => {
    setErrorMsg(null);
    setIsLoading(true);
    try {
      const res = await previewDataset(formData);
      const mapped: EditableTable[] = res.tables.map((t: DatasetPreviewTable) => ({
        source_name: t.table_name,
        table_name: t.table_name,
        row_count: t.row_count,
        columns: t.columns.map((c) => ({ name: c.name, type: c.type, nulls: c.nulls })),
        sample_rows: t.sample_rows.slice(0, 15),
        warnings: t.warnings || [],
      }));
      setPreviewTables(mapped);
    } catch (err) {
      setErrorMsg(extractDetail(err));
    } finally {
      setIsLoading(false);
    }
  };

  const handleFileChosen = (file: File) => {
    setErrorMsg(null);
    if (file.size > MAX_FILE_BYTES) {
      setErrorMsg('File exceeds the 4 MB limit. Please choose a smaller file.');
      return;
    }
    setSelectedFile(file);
    setPastedText('');
    const fd = new FormData();
    fd.append('file', file);
    runPreview(fd);
  };

  const handleTextPreview = () => {
    if (!pastedText.trim()) return;
    setSelectedFile(null);
    const fd = new FormData();
    fd.append('text', pastedText);
    runPreview(fd);
  };

  const handleImport = async () => {
    if (!previewTables || previewTables.length === 0) return;
    setErrorMsg(null);
    setIsLoading(true);
    try {
      const fd = new FormData();
      if (selectedFile) {
        fd.append('file', selectedFile);
      } else {
        fd.append('text', pastedText);
      }
      fd.append(
        'config',
        JSON.stringify({
          tables: previewTables.map((t) => ({
            source_name: t.source_name,
            table_name: t.table_name,
          })),
        })
      );
      const res = await importDataset(fd);
      resetModal();
      onImported(res.imported.length);
      onClose();
    } catch (err) {
      setErrorMsg(extractDetail(err));
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <div className="w-full max-w-3xl max-h-[90vh] overflow-y-auto rounded-2xl border border-border bg-surface p-6 shadow-xl text-ink">
        <div className="flex items-center justify-between mb-4">
          <h2 className="font-display font-bold text-lg">Add Data to My Workspace</h2>
          <button
            type="button"
            onClick={handleClose}
            className="text-muted hover:text-ink text-sm font-semibold"
          >
            Close
          </button>
        </div>

        {!previewTables ? (
          <>
            <div className="flex gap-2 mb-4 border-b border-border pb-2">
              <button
                type="button"
                onClick={() => {
                  setActiveTab('file');
                  setErrorMsg(null);
                }}
                className={`px-3 py-1.5 rounded-lg text-sm font-medium ${
                  activeTab === 'file'
                    ? 'bg-accentTeal/15 text-accentTeal'
                    : 'text-muted hover:text-ink'
                }`}
              >
                Upload file
              </button>
              <button
                type="button"
                onClick={() => {
                  setActiveTab('text');
                  setErrorMsg(null);
                }}
                className={`px-3 py-1.5 rounded-lg text-sm font-medium ${
                  activeTab === 'text'
                    ? 'bg-accentTeal/15 text-accentTeal'
                    : 'text-muted hover:text-ink'
                }`}
              >
                Paste text
              </button>
            </div>

            {activeTab === 'file' ? (
              <div
                onDragOver={(e) => {
                  e.preventDefault();
                  setIsDragging(true);
                }}
                onDragLeave={() => setIsDragging(false)}
                onDrop={(e) => {
                  e.preventDefault();
                  setIsDragging(false);
                  const f = e.dataTransfer.files?.[0];
                  if (f) handleFileChosen(f);
                }}
                onClick={() => fileInputRef.current?.click()}
                className={`border-2 border-dashed rounded-xl p-8 text-center cursor-pointer transition-colors ${
                  isDragging
                    ? 'border-accentTeal bg-accentTeal/5'
                    : 'border-border hover:border-accentTeal/60'
                }`}
              >
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".csv,.xlsx,.xls,.pdf,.txt"
                  className="hidden"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) handleFileChosen(f);
                  }}
                />
                <p className="text-sm font-medium text-ink">
                  Drag &amp; drop a file here, or click to browse
                </p>
                <p className="text-xs text-muted mt-1">
                  Supports .csv, .xlsx, .xls, .pdf, .txt (max 4 MB)
                </p>
              </div>
            ) : (
              <div className="flex flex-col gap-3">
                <textarea
                  rows={6}
                  maxLength={4000}
                  value={pastedText}
                  onChange={(e) => setPastedText(e.target.value)}
                  placeholder="Paste CSV, TSV, markdown table, or structured text..."
                  className="w-full px-3 py-2 rounded-xl border border-border bg-background text-ink text-sm focus:outline-none focus-visible:ring-2 focus-visible:ring-accentTeal"
                />
                <div className="flex items-center justify-between">
                  <span className="text-xs text-muted">{pastedText.length} / 4000</span>
                  <Button
                    variant="primary"
                    disabled={!pastedText.trim() || isLoading}
                    onClick={handleTextPreview}
                  >
                    {isLoading ? 'Loading...' : 'Preview'}
                  </Button>
                </div>
              </div>
            )}

            {isLoading && (
              <div className="mt-4 flex items-center gap-2 text-sm text-muted">
                <span className="inline-block h-4 w-4 animate-spin rounded-full border-2 border-accentTeal border-t-transparent" />
                <span>Analyzing data...</span>
              </div>
            )}
          </>
        ) : (
          <div className="flex flex-col gap-6">
            {previewTables.map((tbl, tIdx) => (
              <div key={tbl.source_name + tIdx} className="border border-border rounded-xl p-4 flex flex-col gap-3">
                <div className="flex items-center justify-between gap-4">
                  <div className="flex-1">
                    <label className="text-xs font-semibold text-muted uppercase block mb-1">
                      Table Name ({tbl.row_count} rows)
                    </label>
                    <input
                      type="text"
                      value={tbl.table_name}
                      onChange={(e) => {
                        const val = e.target.value;
                        setPreviewTables((prev) =>
                          prev
                            ? prev.map((item, idx) =>
                                idx === tIdx ? { ...item, table_name: val } : item
                              )
                            : prev
                        );
                      }}
                      className="w-full px-3 py-1.5 rounded-lg border border-border bg-background text-ink text-sm"
                    />
                  </div>
                </div>

                {tbl.warnings.length > 0 && (
                  <div className="rounded-lg bg-amber-500/10 border border-amber-500/30 px-3 py-2 text-xs text-amber-600 dark:text-amber-400">
                    {tbl.warnings.map((w, i) => (
                      <div key={i}>{w}</div>
                    ))}
                  </div>
                )}

                <div className="overflow-x-auto">
                  <table className="w-full text-xs text-left border-collapse">
                    <thead>
                      <tr className="border-b border-border text-muted">
                        <th className="py-1.5 pr-3">Column</th>
                        <th className="py-1.5 pr-3">Type</th>
                        <th className="py-1.5">Nulls</th>
                      </tr>
                    </thead>
                    <tbody>
                      {tbl.columns.map((col, cIdx) => (
                        <tr key={col.name} className="border-b border-border/50">
                          <td className="py-1.5 pr-3 font-mono">{col.name}</td>
                          <td className="py-1.5 pr-3">
                            <select
                              value={col.type}
                              onChange={(e) => {
                                const newType = e.target.value;
                                setPreviewTables((prev) =>
                                  prev
                                    ? prev.map((item, idx) =>
                                        idx === tIdx
                                          ? {
                                              ...item,
                                              columns: item.columns.map((c, ci) =>
                                                ci === cIdx ? { ...c, type: newType } : c
                                              ),
                                            }
                                          : item
                                      )
                                    : prev
                                );
                              }}
                              className="px-2 py-1 rounded border border-border bg-background text-ink text-xs"
                            >
                              {TYPE_OPTIONS.map((opt) => (
                                <option key={opt} value={opt}>
                                  {opt}
                                </option>
                              ))}
                            </select>
                          </td>
                          <td className="py-1.5">{col.nulls}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                {tbl.sample_rows.length > 0 && (
                  <div className="max-h-48 overflow-auto border border-border rounded-lg">
                    <table className="w-full text-xs text-left border-collapse">
                      <thead className="bg-background sticky top-0">
                        <tr>
                          {tbl.columns.map((c) => (
                            <th key={c.name} className="px-2 py-1.5 border-b border-border font-mono">
                              {c.name}
                            </th>
                          ))}
                        </tr>
                      </thead>
                      <tbody>
                        {tbl.sample_rows.map((row, rIdx) => (
                          <tr key={rIdx} className="border-b border-border/40">
                            {tbl.columns.map((c) => (
                              <td key={c.name} className="px-2 py-1 whitespace-nowrap">
                                {row[c.name] === null || row[c.name] === undefined
                                  ? ''
                                  : String(row[c.name])}
                              </td>
                            ))}
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            ))}

            <div className="flex justify-between items-center pt-2">
              <Button
                variant="secondary"
                disabled={isLoading}
                onClick={() => {
                  setPreviewTables(null);
                  setErrorMsg(null);
                }}
              >
                Back
              </Button>
              <Button variant="primary" disabled={isLoading} onClick={handleImport}>
                {isLoading ? 'Importing...' : 'Import'}
              </Button>
            </div>
          </div>
        )}

        {errorMsg && (
          <p className="mt-4 text-xs text-error font-medium">{errorMsg}</p>
        )}
      </div>
    </div>
  );
};
