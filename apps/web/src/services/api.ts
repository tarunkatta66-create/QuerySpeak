import axios from 'axios';

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL
  ? `${import.meta.env.VITE_API_BASE_URL}/api/v1`
  : 'http://localhost:8000/api/v1';

export const apiClient = axios.create({
  baseURL: API_BASE_URL,
  headers: {
    'Content-Type': 'application/json',
  },
});

// Request interceptor to automatically attach JWT Bearer token
apiClient.interceptors.request.use((config) => {
  const token = localStorage.getItem('queryspeak_access_token');
  if (token) {
    config.headers.Authorization = `Bearer ${token}`;
  }
  return config;
}, (error) => {
  return Promise.reject(error);
});

let hasHandledUnauthorized = false;

apiClient.interceptors.response.use(
  (response) => response,
  (error) => {
    const statusCode = error?.response?.status;
    const reqUrl = String(error?.config?.url || '');
    if (
      statusCode === 401 &&
      !reqUrl.includes('/auth/login') &&
      !reqUrl.includes('/auth/register') &&
      !hasHandledUnauthorized
    ) {
      hasHandledUnauthorized = true;
      localStorage.removeItem('queryspeak_access_token');
      window.location.reload();
    }
    return Promise.reject(error);
  }
);

export interface UserOut {
  id: number;
  email: string;
  full_name?: string;
  created_at: string;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export interface QueryGenerateResponse {
  type?: 'result';
  natural_language_query: string;
  generated_sql: string;
  columns: string[];
  rows: Array<Record<string, unknown>>;
  execution_time_ms: number;
  was_successful: boolean;
  truncated?: boolean;
  explanation?: string;
  error?: string;
}

export interface QueryPlanResponse {
  type: 'plan';
  plan_token: string;
  kind: string;
  table: string | null;
  summary: string;
  sql: string;
  risk: 'low' | 'medium' | 'high';
  needs_typed_confirm: boolean;
  confirm_phrase: string | null;
  affected_rows: number | null;
  before_sample: Array<Record<string, unknown>>;
}

export interface QueryErrorResponse {
  type: 'error';
  message: string;
}

export type QueryGenerateEnvelope =
  | QueryGenerateResponse
  | QueryPlanResponse
  | QueryErrorResponse;

export async function registerUser(email: string, password: string, fullName?: string): Promise<UserOut> {
  const res = await apiClient.post<UserOut>('/auth/register', {
    email,
    password,
    full_name: fullName,
  });
  return res.data;
}

export async function loginUser(email: string, password: string): Promise<TokenResponse> {
  const res = await apiClient.post<TokenResponse>('/auth/login', {
    email,
    password,
  });
  return res.data;
}

export async function getCurrentUser(): Promise<UserOut> {
  const res = await apiClient.get<UserOut>('/auth/me');
  return res.data;
}

export async function generateQuery(
  prompt: string,
  source: 'demo' | 'sandbox' = 'demo'
): Promise<QueryGenerateEnvelope> {
  const res = await apiClient.post<QueryGenerateEnvelope>('/query/generate', {
    prompt,
    source,
  });
  return res.data;
}

export async function confirmPlan(
  plan_token: string,
  confirm_text?: string
): Promise<{ ok: boolean; rowcount: number; undo_id: number | null }> {
  const res = await apiClient.post<{ ok: boolean; rowcount: number; undo_id: number | null }>(
    '/query/confirm',
    { plan_token, confirm_text }
  );
  return res.data;
}

export async function undoAction(undo_id: number): Promise<{ ok: boolean }> {
  const res = await apiClient.post<{ ok: boolean }>(`/undo/${undo_id}`);
  return res.data;
}

export interface ActivityItem {
  id: number;
  plan_id: string;
  kind: string;
  table_name: string | null;
  sql: string;
  status: string;
  rowcount: number | null;
  created_at: string | null;
  undoable: boolean;
  undo_id: number | null;
}

export async function getActivity(limit = 30): Promise<{ items: ActivityItem[] }> {
  const res = await apiClient.get<{ items: ActivityItem[] }>(`/activity?limit=${limit}`);
  return res.data;
}

export async function executeSql(sql: string): Promise<QueryGenerateResponse> {
  const res = await apiClient.post<QueryGenerateResponse>('/query/execute-sql', {
    sql,
  });
  return res.data;
}

export interface DatasetPreviewColumn {
  name: string;
  type: string;
  nulls: number;
  sample: unknown;
}

export interface DatasetPreviewTable {
  table_name: string;
  source: string;
  row_count: number;
  columns: DatasetPreviewColumn[];
  sample_rows: Array<Record<string, unknown>>;
  warnings: string[];
}

export interface DatasetPreviewResponse {
  tables: DatasetPreviewTable[];
}

export interface DatasetImportResponse {
  imported: Array<{ table: string; rows: number; columns: number }>;
}

export interface SandboxTableInfo {
  name: string;
  columns: Array<{ name: string; type: string }>;
  rows: number;
}

export async function previewDataset(formData: FormData): Promise<DatasetPreviewResponse> {
  const res = await apiClient.post<DatasetPreviewResponse>('/datasets/preview', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return res.data;
}

export async function importDataset(formData: FormData): Promise<DatasetImportResponse> {
  const res = await apiClient.post<DatasetImportResponse>('/datasets/import', formData, {
    headers: { 'Content-Type': 'multipart/form-data' },
  });
  return res.data;
}

export async function listSandboxTables(): Promise<{ tables: SandboxTableInfo[] }> {
  const res = await apiClient.get<{ tables: SandboxTableInfo[] }>('/datasets/tables');
  return res.data;
}

export async function deleteSandboxTable(table: string): Promise<void> {
  await apiClient.delete(`/datasets/${encodeURIComponent(table)}`);
}
