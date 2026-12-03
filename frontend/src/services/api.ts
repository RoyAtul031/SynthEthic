import {
  AuthResponse,
  ComplianceCertificate,
  DatasetItem,
  DatasetPreview,
  EvaluationReport,
  SynthesisConfig,
  SynthesisStartResponse,
  TrainingMetricEntry,
  TwinDataPayload,
  User,
} from '../types';

const envApiUrl = (import.meta as any).env?.VITE_API_URL || '';
const API_BASE = envApiUrl ? `${envApiUrl}/api/v1` : '/api/v1';

const TOKEN_STORAGE_KEY = 'synthethic_token';

async function parseErrorMessage(res: Response, fallback: string): Promise<string> {
  try {
    const body = await res.json();
    if (typeof body?.detail === 'string') {
      return body.detail;
    }
    if (Array.isArray(body?.detail) && body.detail.length > 0) {
      return body.detail.map((d: any) => d?.msg || JSON.stringify(d)).join('; ');
    }
    if (typeof body?.message === 'string') {
      return body.message;
    }
  } catch {
    try {
      const text = await res.text();
      if (text) return text;
    } catch {
      // ignore body read error
    }
  }
  return `${fallback} (HTTP ${res.status})`;
}

export const api = {
  getToken(): string | null {
    const direct = localStorage.getItem(TOKEN_STORAGE_KEY);
    if (direct) return direct;
    try {
      const savedUser = localStorage.getItem('synthethic_user');
      if (savedUser) {
        const parsed = JSON.parse(savedUser);
        return parsed?.token || null;
      }
    } catch {
      return null;
    }
    return null;
  },

  setToken(token: string | null): void {
    if (token) {
      localStorage.setItem(TOKEN_STORAGE_KEY, token);
    } else {
      localStorage.removeItem(TOKEN_STORAGE_KEY);
    }
  },

  authHeaders(extra: Record<string, string> = {}): Record<string, string> {
    const headers: Record<string, string> = { ...extra };
    const token = this.getToken();
    if (token) {
      headers['Authorization'] = `Bearer ${token}`;
    }
    return headers;
  },

  async login(email: string, password: string): Promise<AuthResponse> {
    const res = await fetch(`${API_BASE}/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Sign in failed'));
    }
    const data: AuthResponse = await res.json();
    this.setToken(data.access_token);
    return data;
  },

  async register(payload: {
    email: string;
    password: string;
    name: string;
    organization: string;
    role: string;
  }): Promise<AuthResponse> {
    const res = await fetch(`${API_BASE}/auth/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Registration failed'));
    }
    const data: AuthResponse = await res.json();
    this.setToken(data.access_token);
    return data;
  },

  async getMe(): Promise<User> {
    const res = await fetch(`${API_BASE}/auth/me`, {
      headers: this.authHeaders(),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Session validation failed'));
    }
    return await res.json();
  },

  async getDatasets(): Promise<DatasetItem[]> {
    const res = await fetch(`${API_BASE}/datasets`, {
      headers: this.authHeaders(),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Failed to fetch datasets'));
    }
    const data = await res.json();
    return data.datasets;
  },

  async getDatasetPreview(datasetId: string): Promise<DatasetPreview> {
    const res = await fetch(`${API_BASE}/datasets/${encodeURIComponent(datasetId)}`, {
      headers: this.authHeaders(),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Failed to fetch dataset preview'));
    }
    return await res.json();
  },

  async uploadDataset(file: File): Promise<{ dataset_id: string; rows: number; columns: string[] }> {
    const formData = new FormData();
    formData.append('file', file);
    const res = await fetch(`${API_BASE}/datasets/upload`, {
      method: 'POST',
      headers: this.authHeaders(),
      body: formData,
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Upload failed'));
    }
    return await res.json();
  },

  async startSynthesis(config: SynthesisConfig): Promise<SynthesisStartResponse> {
    const res = await fetch(`${API_BASE}/synthesis/start`, {
      method: 'POST',
      headers: this.authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(config),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Synthesis job failed to start'));
    }
    return await res.json();
  },

  async getJobProgress(jobId: string): Promise<{ job_id: string; dataset_id?: string; status: any; history: TrainingMetricEntry[] }> {
    const res = await fetch(`${API_BASE}/synthesis/${encodeURIComponent(jobId)}/progress`, {
      headers: this.authHeaders(),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Failed to fetch job progress'));
    }
    return await res.json();
  },

  async getEvaluation(jobId: string): Promise<EvaluationReport> {
    const res = await fetch(`${API_BASE}/synthesis/${encodeURIComponent(jobId)}/evaluation`, {
      headers: this.authHeaders(),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Failed to fetch evaluation report'));
    }
    return await res.json();
  },

  async getTwinData(jobId: string, page = 1, pageSize = 15): Promise<TwinDataPayload> {
    const res = await fetch(
      `${API_BASE}/synthesis/${encodeURIComponent(jobId)}/data?page=${page}&page_size=${pageSize}`,
      { headers: this.authHeaders() }
    );
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Failed to fetch synthetic twin data'));
    }
    return await res.json();
  },

  async getComplianceReport(jobId: string): Promise<ComplianceCertificate> {
    const res = await fetch(`${API_BASE}/synthesis/${encodeURIComponent(jobId)}/compliance-report`, {
      headers: this.authHeaders(),
    });
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Failed to fetch compliance certificate'));
    }
    return await res.json();
  },

  async exportTwin(jobId: string, format: 'csv' | 'json' | 'sql'): Promise<void> {
    const res = await fetch(
      `${API_BASE}/synthesis/${encodeURIComponent(jobId)}/export?format=${format}`,
      { headers: this.authHeaders() }
    );
    if (!res.ok) {
      throw new Error(await parseErrorMessage(res, 'Failed to export synthetic twin'));
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = `synthethic_twin_${jobId}.${format}`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  },
};
