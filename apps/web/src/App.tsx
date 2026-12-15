import { useState, useEffect, useRef } from 'react';
import { ThemeProvider } from './components/ui/ThemeProvider';
import { AppShell } from './components/ui/AppShell';
import { AuthModal } from './components/ui/AuthModal';
import { HistoryRail, HistoryItem } from './components/HistoryRail';
import { QueryStage } from './components/QueryStage';
import { ResultsPanel, ResultsData, SavedQuery } from './components/ResultsPanel';
import { OrbStatus } from './components/VoiceOrb';
import { DashboardPage } from './pages/DashboardPage';
import { ImportDataModal } from './components/ImportDataModal';
import { PlanCard } from './components/PlanCard';
import { Card } from './components/ui/Card';
import { Button } from './components/ui/Button';
import {
  generateQuery,
  confirmPlan,
  undoAction,
  getActivity,
  executeSql,
  getCurrentUser,
  listSandboxTables,
  deleteSandboxTable,
  QueryPlanResponse,
  ActivityItem,
  SandboxTableInfo,
  UserOut,
} from './services/api';

const ORB_STATES: OrbStatus[] = ['idle', 'listening', 'thinking', 'done', 'error'];

function MainApp() {
  const [activeTab, setActiveTab] = useState<'workspace' | 'dashboard'>('workspace');
  const [currentUser, setCurrentUser] = useState<UserOut | null>(null);
  const [isAuthOpen, setIsAuthOpen] = useState(false);

  // Workspace states
  const [historyItems, setHistoryItems] = useState<HistoryItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [orbStatusIndex, setOrbStatusIndex] = useState<number>(0); // Default 'idle'
  const [transcript, setTranscript] = useState<string>('');
  const [sqlQuery, setSqlQuery] = useState<string>('');
  const [results, setResults] = useState<ResultsData | null>(null);
  const [activeQueryTitle, setActiveQueryTitle] = useState<string>('Query Results');
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [source, setSource] = useState<'demo' | 'sandbox'>('demo');
  const [sandboxTables, setSandboxTables] = useState<SandboxTableInfo[]>([]);
  const [isImportModalOpen, setIsImportModalOpen] = useState(false);
  const [toastMessage, setToastMessage] = useState<string | null>(null);
  const [toastUndoId, setToastUndoId] = useState<number | null>(null);
  const [isUndoingToast, setIsUndoingToast] = useState(false);
  const [activePlan, setActivePlan] = useState<QueryPlanResponse | null>(null);
  const [isConfirmingPlan, setIsConfirmingPlan] = useState(false);
  const [confirmError, setConfirmError] = useState<string | null>(null);
  const [isVoiceOriginated, setIsVoiceOriginated] = useState(false);
  const [isActivityOpen, setIsActivityOpen] = useState(false);
  const [activityItems, setActivityItems] = useState<ActivityItem[]>([]);
  const queryRequestCounterRef = useRef(0);

  const orbStatus = ORB_STATES[orbStatusIndex];

  // Load user on mount if token exists
  useEffect(() => {
    const token = localStorage.getItem('queryspeak_access_token');
    if (token) {
      getCurrentUser()
        .then((user) => setCurrentUser(user))
        .catch(() => {
          localStorage.removeItem('queryspeak_access_token');
          localStorage.removeItem('queryspeak_refresh_token');
        });
    }
  }, []);

  const refreshSandboxTables = async () => {
    try {
      const res = await listSandboxTables();
      setSandboxTables(res.tables);
    } catch {
      setSandboxTables([]);
    }
  };

  useEffect(() => {
    if (source === 'sandbox' && currentUser) {
      refreshSandboxTables();
    }
  }, [source, currentUser]);

  const refreshActivity = async () => {
    try {
      const res = await getActivity(30);
      setActivityItems(res.items);
    } catch {
      setActivityItems([]);
    }
  };

  useEffect(() => {
    if (isActivityOpen && currentUser) {
      refreshActivity();
    }
  }, [isActivityOpen, currentUser]);

  const formatRelativeTime = (iso: string | null): string => {
    if (!iso) return '';
    const diffSec = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000));
    if (diffSec < 60) return `${diffSec}s ago`;
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}m ago`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr}h ago`;
    return `${Math.floor(diffHr / 24)}d ago`;
  };

  const handleSourceChange = (nextSource: 'demo' | 'sandbox') => {
    if (nextSource === source) return;
    queryRequestCounterRef.current += 1;
    setSource(nextSource);
    setResults(null);
    setSqlQuery('');
    setActivePlan(null);
    setConfirmError(null);
    setActiveQueryTitle('Query Results');
    setErrorMessage(null);
    setOrbStatusIndex(0);
  };

  const handleDeleteTable = async (tableName: string) => {
    const confirmed = window.confirm(
      `Delete table '${tableName}'? This can be undone within 24 hours.`
    );
    if (!confirmed) return;
    try {
      await deleteSandboxTable(tableName);
      await refreshSandboxTables();
    } catch (err) {
      console.error('Failed to delete table:', err);
    }
  };

  const handleLogout = () => {
    localStorage.removeItem('queryspeak_access_token');
    localStorage.removeItem('queryspeak_refresh_token');
    setCurrentUser(null);
  };

  const extractErrorMessage = (err: any): string => {
    const detail = err?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    const error = err?.response?.data?.error;
    if (typeof error === 'string' && error.trim()) return error;
    return 'Something went wrong. Please try again.';
  };

  const handleRunPrompt = async (promptText: string) => {
    const promptToRun = promptText.trim();
    if (!promptToRun || orbStatus === 'thinking') return;

    const requestId = ++queryRequestCounterRef.current;
    setErrorMessage(null);
    setConfirmError(null);
    setOrbStatusIndex(2); // 'thinking'

    try {
      const response = await generateQuery(promptToRun, source);
      if (queryRequestCounterRef.current !== requestId) return;

      if (response.type === 'plan') {
        setResults(null);
        setSqlQuery('');
        setActiveQueryTitle('Query Results');
        setActivePlan(response);
        setOrbStatusIndex(0); // 'idle'
        if (isVoiceOriginated && typeof window !== 'undefined' && 'speechSynthesis' in window) {
          window.speechSynthesis.speak(new SpeechSynthesisUtterance(response.summary));
        }
        return;
      }

      if (response.type === 'error') {
        setResults(null);
        setSqlQuery('');
        setActivePlan(null);
        setActiveQueryTitle('Query Results');
        setErrorMessage(response.message || 'Something went wrong. Please try again.');
        setOrbStatusIndex(4); // 'error'
        return;
      }

      setActivePlan(null);
      setSqlQuery(response.generated_sql);
      const resData: ResultsData = {
        columns: response.columns,
        rows: response.rows,
      };
      setResults(resData);
      setActiveQueryTitle(promptToRun);
      setOrbStatusIndex(3); // 'done'

      const newHistoryItem: HistoryItem = {
        id: String(Date.now()),
        query: promptToRun,
        timestamp: 'Just now',
        sql: response.generated_sql,
        results: resData,
      };
      setHistoryItems((prev) => [newHistoryItem, ...prev]);
      setSelectedId(newHistoryItem.id);
    } catch (err) {
      if (queryRequestCounterRef.current !== requestId) return;
      console.error('Text-to-SQL API error:', err);
      setResults(null);
      setSqlQuery('');
      setActivePlan(null);
      setActiveQueryTitle('Query Results');
      setErrorMessage(extractErrorMessage(err));
      setOrbStatusIndex(4); // 'error'
    }
  };

  const handleConfirmPlan = async (confirmText?: string) => {
    if (!activePlan) return;
    setIsConfirmingPlan(true);
    setConfirmError(null);
    try {
      const res = await confirmPlan(activePlan.plan_token, confirmText);
      setActivePlan(null);
      setToastMessage(`Done. ${res.rowcount} row(s) affected.`);
      setToastUndoId(res.undo_id);
      setIsUndoingToast(false);
      await refreshSandboxTables();
      if (isActivityOpen) {
        await refreshActivity();
      }
    } catch (err) {
      setConfirmError(extractErrorMessage(err));
    } finally {
      setIsConfirmingPlan(false);
    }
  };

  const handleUndoById = async (undoId: number, fromToast = false) => {
    if (fromToast) setIsUndoingToast(true);
    try {
      await undoAction(undoId);
      if (fromToast) {
        setToastMessage('Undone.');
        setToastUndoId(null);
      }
      await refreshSandboxTables();
      if (isActivityOpen) {
        await refreshActivity();
      }
    } catch (err) {
      setToastMessage(extractErrorMessage(err));
      setToastUndoId(null);
    } finally {
      if (fromToast) setIsUndoingToast(false);
    }
  };

  const handleToggleOrbStatus = async (targetStatus?: OrbStatus) => {
    if (targetStatus === 'idle') {
      setOrbStatusIndex(0);
      return;
    }
    if (targetStatus === 'error') {
      setOrbStatusIndex(4);
      return;
    }

    const nextIndex = (orbStatusIndex + 1) % ORB_STATES.length;
    const nextStatus = ORB_STATES[nextIndex];

    if (nextStatus === 'listening') {
      setErrorMessage(null);
      setOrbStatusIndex(1);
      return;
    }

    if (orbStatus === 'listening') {
      setOrbStatusIndex(0); // 'idle'
      return;
    }

    setOrbStatusIndex(nextIndex);
  };

  const handleSelectHistory = (item: HistoryItem) => {
    setSelectedId(item.id);
    setTranscript(item.query);
    setSqlQuery(item.sql);
    setResults(item.results);
    setActiveQueryTitle(item.query);
    setErrorMessage(null);
    setOrbStatusIndex(3); // 'done'
  };

  const handleRunQuery = async (sql: string) => {
    if (!sql || !sql.trim()) return;
    try {
      setOrbStatusIndex(2); // 'thinking'
      const response = await executeSql(sql);
      setSqlQuery(sql);
      setResults({
        columns: response.columns,
        rows: response.rows,
      });
      setOrbStatusIndex(3); // 'done'
    } catch {
      setOrbStatusIndex(4); // 'error'
    }
  };

  const handleReRunFromDashboard = (saved: SavedQuery) => {
    setTranscript(saved.query);
    setSqlQuery(saved.sql);
    setResults(saved.results);
    setActiveQueryTitle(saved.query);
    setErrorMessage(null);
    setOrbStatusIndex(3);
    setActiveTab('workspace');
  };

  return (
    <>
      <AppShell
        activeTab={activeTab}
        onTabChange={setActiveTab}
        currentUser={currentUser}
        onOpenAuth={() => setIsAuthOpen(true)}
        onLogout={handleLogout}
        leftSidebar={
          activeTab === 'workspace' ? (
            <div className="flex flex-col gap-4">
              <HistoryRail
                items={historyItems}
                selectedId={selectedId}
                onSelectItem={handleSelectHistory}
              />
              {source === 'sandbox' && (
                <Card className="p-4 flex flex-col gap-2">
                  <div className="flex items-center justify-between">
                    <h3 className="text-xs font-semibold text-muted uppercase tracking-wider">
                      My Data
                    </h3>
                    <button
                      type="button"
                      onClick={() => setIsImportModalOpen(true)}
                      className="text-xs font-medium text-accentTeal hover:underline"
                    >
                      + Add
                    </button>
                  </div>
                  {sandboxTables.length === 0 ? (
                    <p className="text-xs text-muted">No tables yet.</p>
                  ) : (
                    <ul className="flex flex-col gap-1.5">
                      {sandboxTables.map((tbl) => (
                        <li
                          key={tbl.name}
                          className="flex items-center justify-between text-xs py-1 px-2 rounded-lg bg-background border border-border/60"
                        >
                          <div className="truncate pr-2">
                            <span className="font-mono font-medium text-ink">{tbl.name}</span>
                            <span className="text-muted ml-1.5">
                              ({tbl.rows}r, {tbl.columns.length}c)
                            </span>
                          </div>
                          <button
                            type="button"
                            title={`Delete ${tbl.name}`}
                            onClick={() => handleDeleteTable(tbl.name)}
                            className="text-muted hover:text-error shrink-0"
                          >
                            <svg
                              xmlns="http://www.w3.org/2000/svg"
                              className="h-3.5 w-3.5"
                              viewBox="0 0 24 24"
                              fill="none"
                              stroke="currentColor"
                              strokeWidth="2"
                              strokeLinecap="round"
                              strokeLinejoin="round"
                            >
                              <polyline points="3 6 5 6 21 6" />
                              <path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />
                              <path d="M10 11v6" />
                              <path d="M14 11v6" />
                            </svg>
                          </button>
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>
              )}
              {source === 'sandbox' && (
                <Card className="p-4 flex flex-col gap-2">
                  <button
                    type="button"
                    onClick={() => setIsActivityOpen((prev) => !prev)}
                    className="flex items-center justify-between w-full text-xs font-semibold text-muted uppercase tracking-wider"
                  >
                    <span>Activity</span>
                    <span>{isActivityOpen ? '−' : '+'}</span>
                  </button>
                  {isActivityOpen && (
                    activityItems.length === 0 ? (
                      <p className="text-xs text-muted">No activity yet.</p>
                    ) : (
                      <ul className="flex flex-col gap-2 max-h-60 overflow-y-auto">
                        {activityItems.map((act) => (
                          <li
                            key={act.id}
                            className="flex items-center justify-between text-xs py-1.5 px-2 rounded-lg bg-background border border-border/60"
                          >
                            <div className="truncate pr-2">
                              <div className="font-medium text-ink">
                                {act.kind.toUpperCase()} {act.table_name || ''}
                              </div>
                              <div className="text-[11px] text-muted">
                                {formatRelativeTime(act.created_at)} · {act.status}
                                {act.rowcount !== null ? ` · ${act.rowcount}r` : ''}
                              </div>
                            </div>
                            {act.undoable && act.undo_id !== null && (
                              <button
                                type="button"
                                onClick={() => handleUndoById(act.undo_id!, false)}
                                className="text-xs font-semibold text-accentTeal hover:underline shrink-0"
                              >
                                Undo
                              </button>
                            )}
                          </li>
                        ))}
                      </ul>
                    )
                  )}
                </Card>
              )}
            </div>
          ) : undefined
        }
        rightSidebar={
          activeTab === 'workspace' ? (
            activePlan ? (
              <PlanCard
                plan={activePlan}
                onConfirm={handleConfirmPlan}
                onCancel={() => {
                  setActivePlan(null);
                  setConfirmError(null);
                  setOrbStatusIndex(0);
                }}
                isConfirming={isConfirmingPlan}
                confirmError={confirmError}
              />
            ) : source === 'sandbox' && sandboxTables.length === 0 && !results ? (
              <Card className="p-6 flex flex-col items-center justify-center text-center gap-4">
                <p className="text-sm text-muted">No data yet in your workspace.</p>
                <Button variant="primary" onClick={() => setIsImportModalOpen(true)}>
                  Add Data
                </Button>
              </Card>
            ) : (
              <ResultsPanel
                data={results}
                queryTitle={activeQueryTitle}
                activeSQL={sqlQuery}
              />
            )
          ) : undefined
        }
      >
        {activeTab === 'workspace' ? (
          <div className="flex flex-col gap-4">
            <div className="flex items-center justify-between">
              <div className="inline-flex rounded-xl border border-border bg-surface p-1">
                <button
                  type="button"
                  onClick={() => handleSourceChange('demo')}
                  className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
                    source === 'demo'
                      ? 'bg-accentTeal text-white'
                      : 'text-muted hover:text-ink'
                  }`}
                >
                  Demo Data
                </button>
                <button
                  type="button"
                  onClick={() => handleSourceChange('sandbox')}
                  className={`px-3 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
                    source === 'sandbox'
                      ? 'bg-accentTeal text-white'
                      : 'text-muted hover:text-ink'
                  }`}
                >
                  My Workspace
                </button>
              </div>
              {source === 'sandbox' && (
                <Button variant="primary" onClick={() => setIsImportModalOpen(true)}>
                  Add Data
                </Button>
              )}
            </div>

            {toastMessage && (
              <div className="rounded-xl bg-success/15 border border-success/30 px-4 py-2 text-xs text-success font-medium flex items-center justify-between gap-3">
                <span>{toastMessage}</span>
                {toastUndoId !== null && (
                  <button
                    type="button"
                    disabled={isUndoingToast}
                    onClick={() => handleUndoById(toastUndoId, true)}
                    className="font-semibold underline hover:opacity-80 disabled:opacity-50"
                  >
                    {isUndoingToast ? 'Undoing...' : 'Undo'}
                  </button>
                )}
              </div>
            )}

            <QueryStage
              orbStatus={orbStatus}
              onToggleOrbStatus={handleToggleOrbStatus}
              transcript={transcript}
              onTranscriptChange={(text, fromVoice) => {
                setTranscript(text);
                setIsVoiceOriginated(Boolean(fromVoice));
              }}
              sqlQuery={sqlQuery}
              onRunQuery={handleRunQuery}
              onRunPrompt={handleRunPrompt}
              errorMessage={errorMessage}
            />
          </div>
        ) : (
          <DashboardPage onReRunQuery={handleReRunFromDashboard} />
        )}
      </AppShell>

      <AuthModal
        isOpen={isAuthOpen}
        onClose={() => setIsAuthOpen(false)}
        onSuccess={(user) => setCurrentUser(user)}
      />

      <ImportDataModal
        isOpen={isImportModalOpen}
        onClose={() => setIsImportModalOpen(false)}
        onImported={(count) => {
          refreshSandboxTables();
          setToastMessage(`Imported ${count} table(s)`);
          setTimeout(() => setToastMessage(null), 4000);
        }}
      />
    </>
  );
}

export default function App() {
  return (
    <ThemeProvider>
      <MainApp />
    </ThemeProvider>
  );
}
