import React, { useEffect, useRef, useState } from 'react';
import { Header } from './components/Header';
import { MetricCards } from './components/MetricCards';
import { DatasetPanel } from './components/DatasetPanel';
import { TrainingMonitor } from './components/TrainingMonitor';
import { UtilityReport } from './components/UtilityReport';
import { PrivacyAudit } from './components/PrivacyAudit';
import { TwinDataExplorer } from './components/TwinDataExplorer';
import { HyperparamsModal } from './components/HyperparamsModal';
import { ExportModal } from './components/ExportModal';
import { ComplianceModal } from './components/ComplianceModal';
import { AuthModal } from './components/AuthModal';
import { LandingPage } from './components/LandingPage';

import { api } from './services/api';
import {
  DatasetItem,
  DatasetPreview,
  EvaluationReport,
  SynthesisConfig,
  TrainingMetricEntry,
  TwinDataPayload,
  User,
} from './types';
import { AlertTriangle, BarChart3, Database, Lock, ShieldCheck, Sparkles } from 'lucide-react';

export const App: React.FC = () => {
  const [currentView, setCurrentView] = useState<'landing' | 'studio'>('landing');
  const [user, setUser] = useState<User | null>(() => {
    try {
      const saved = localStorage.getItem('synthethic_user');
      const token = localStorage.getItem('synthethic_token');
      if (saved && token) {
        return { ...JSON.parse(saved), token };
      }
      return null;
    } catch {
      return null;
    }
  });

  // Navigation & Modal states
  const [isAuthOpen, setIsAuthOpen] = useState(false);
  const [isConfigOpen, setIsConfigOpen] = useState(false);
  const [isComplianceOpen, setIsComplianceOpen] = useState(false);
  const [isExportOpen, setIsExportOpen] = useState(false);
  const [activeTab, setActiveTab] = useState<'twin' | 'utility' | 'privacy'>('twin');
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  // Datasets state
  const [datasets, setDatasets] = useState<DatasetItem[]>([]);
  const [selectedDatasetId, setSelectedDatasetId] = useState<string>('bench_healthcare_hipaa');
  const [datasetPreview, setDatasetPreview] = useState<DatasetPreview | null>(null);

  // Training & Synthesis state
  const [config, setConfig] = useState<SynthesisConfig>({
    dataset_id: 'bench_healthcare_hipaa',
    epsilon: 1.0,
    delta: 1e-5,
    epochs: 30,
    batch_size: 64,
    latent_dim: 32,
    learning_rate: 0.002,
    noise_mechanism: 'gaussian',
  });

  const [isTraining, setIsTraining] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [trainingHistory, setTrainingHistory] = useState<TrainingMetricEntry[]>([]);
  const [evaluation, setEvaluation] = useState<EvaluationReport | null>(null);
  const [twinData, setTwinData] = useState<TwinDataPayload | null>(null);
  const [isTableLoading, setIsTableLoading] = useState(false);

  const pollTimerRef = useRef<number | null>(null);

  const stopPolling = () => {
    if (pollTimerRef.current !== null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  };

  useEffect(() => {
    return () => stopPolling();
  }, []);

  const clearSession = () => {
    stopPolling();
    setUser(null);
    api.setToken(null);
    localStorage.removeItem('synthethic_user');
    setDatasetPreview(null);
    setActiveJobId(null);
    setEvaluation(null);
    setTwinData(null);
    setTrainingHistory([]);
  };

  // Validate stored JWT on initial mount
  useEffect(() => {
    const token = api.getToken();
    if (!token) {
      if (user) clearSession();
      return;
    }
    api
      .getMe()
      .then((me) => {
        const nextUser: User = { ...me, token };
        setUser(nextUser);
        localStorage.setItem('synthethic_user', JSON.stringify(nextUser));
      })
      .catch(() => {
        clearSession();
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const loadDatasets = async () => {
    try {
      setErrorBanner(null);
      const list = await api.getDatasets();
      setDatasets(list);
      if (list.length > 0) {
        const currentExists = list.some((d) => d.id === selectedDatasetId);
        const targetId = currentExists ? selectedDatasetId : list[0].id;
        setSelectedDatasetId(targetId);
        setConfig((prev) => ({ ...prev, dataset_id: targetId }));
        if (api.getToken()) {
          await loadPreview(targetId);
        }
      }
    } catch (err: any) {
      setErrorBanner(err?.message || 'Failed to load datasets from backend API.');
    }
  };

  const loadPreview = async (id: string) => {
    if (!api.getToken()) return;
    try {
      setErrorBanner(null);
      const prev = await api.getDatasetPreview(id);
      setDatasetPreview(prev);
    } catch (err: any) {
      setErrorBanner(err?.message || 'Failed to load dataset preview.');
    }
  };

  useEffect(() => {
    if (currentView === 'studio') {
      loadDatasets();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [currentView, user?.token]);

  const handleSelectDataset = (id: string) => {
    setSelectedDatasetId(id);
    setConfig((prev) => ({ ...prev, dataset_id: id }));
    loadPreview(id);
  };

  const handleUploadFile = async (file: File) => {
    if (!api.getToken()) {
      setIsAuthOpen(true);
      return;
    }
    try {
      setErrorBanner(null);
      const res = await api.uploadDataset(file);
      await loadDatasets();
      handleSelectDataset(res.dataset_id);
    } catch (err: any) {
      setErrorBanner(`Upload error: ${err?.message || 'Unable to upload CSV'}`);
    }
  };

  const handleStartSynthesis = async () => {
    if (!api.getToken()) {
      setIsAuthOpen(true);
      return;
    }
    stopPolling();
    setIsTraining(true);
    setTrainingHistory([]);
    setErrorBanner(null);

    try {
      const startRes = await api.startSynthesis(config);
      const jobId = startRes.job_id;
      setActiveJobId(jobId);

      const pollOnce = async () => {
        try {
          const progress = await api.getJobProgress(jobId);
          setTrainingHistory(progress.history || []);
          const jobState = progress.status?.status;

          if (jobState === 'completed') {
            stopPolling();
            const [evalRes, dataRes] = await Promise.all([
              api.getEvaluation(jobId),
              api.getTwinData(jobId, 1, 15),
            ]);
            setEvaluation(evalRes);
            setTwinData(dataRes);
            setIsTraining(false);
          } else if (jobState === 'failed') {
            stopPolling();
            setErrorBanner(progress.status?.error || 'Synthesis job failed on backend.');
            setIsTraining(false);
          }
        } catch (pollErr: any) {
          stopPolling();
          setErrorBanner(pollErr?.message || 'Failed while polling synthesis progress.');
          setIsTraining(false);
        }
      };

      await pollOnce();
      pollTimerRef.current = window.setInterval(pollOnce, 400);
    } catch (err: any) {
      stopPolling();
      setErrorBanner(`Synthesis failed: ${err?.message || 'Request rejected'}`);
      setIsTraining(false);
    }
  };

  const handlePageChange = async (newPage: number) => {
    if (!activeJobId) return;
    setIsTableLoading(true);
    try {
      const data = await api.getTwinData(activeJobId, newPage, 15);
      setTwinData(data);
    } catch (err: any) {
      setErrorBanner(err?.message || 'Failed to load synthetic twin page.');
    } finally {
      setIsTableLoading(false);
    }
  };

  const handleLoginSuccess = (loggedUser: User) => {
    if (loggedUser.token) {
      api.setToken(loggedUser.token);
    }
    setUser(loggedUser);
    localStorage.setItem('synthethic_user', JSON.stringify(loggedUser));
    setIsAuthOpen(false);
    setErrorBanner(null);
  };

  if (currentView === 'landing') {
    return (
      <LandingPage
        onEnterStudio={(loggedUser) => {
          if (loggedUser) {
            handleLoginSuccess(loggedUser);
          }
          setCurrentView('studio');
          if (!loggedUser && !api.getToken()) {
            setIsAuthOpen(true);
          }
        }}
      />
    );
  }

  return (
    <div className="min-h-screen bg-[#080c14] text-slate-100 flex flex-col selection:bg-brand-500 selection:text-white">
      {/* Enterprise Top Navigation */}
      <Header
        onOpenConfig={() => setIsConfigOpen(true)}
        onOpenCompliance={() => setIsComplianceOpen(true)}
        onOpenExport={() => setIsExportOpen(true)}
        hasTrainedTwin={!!twinData}
        isTraining={isTraining}
        epsilonBudget={config.epsilon}
        user={user}
        onReturnLanding={() => {
          stopPolling();
          setCurrentView('landing');
        }}
        onSignOut={() => {
          clearSession();
          setCurrentView('landing');
        }}
      />

      {/* Main Content Area */}
      <main className="flex-1 max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 py-8 space-y-8">
        {/* Hero Title & Mission Tagline */}
        <div className="flex flex-col md:flex-row md:items-end justify-between gap-4 pb-2">
          <div>
            <div className="inline-flex items-center space-x-2 px-3 py-1 rounded-full bg-brand-950/80 border border-brand-500/30 text-brand-300 text-xs font-mono mb-3">
              <Sparkles className="w-3.5 h-3.5 text-brand-400" />
              <span>Decentralized Data-as-a-Service • 0% Real User PII</span>
            </div>
            <h1 className="text-2xl sm:text-3xl font-extrabold tracking-tight text-white font-mono">
              Privacy-Preserving{' '}
              <span className="bg-gradient-to-r from-brand-400 via-cyan-400 to-purple-400 bg-clip-text text-transparent">
                Synthetic Twin
              </span>{' '}
              Studio
            </h1>
            <p className="text-xs sm:text-sm text-slate-400 mt-1 max-w-2xl">
              Eliminate GDPR & HIPAA regulatory exposure. Generate mathematically private tabular database twins with preserved joint distributions, correlation matrices, and verifiable Rényi Differential Privacy.
            </p>
          </div>

          {!user && (
            <button
              onClick={() => setIsAuthOpen(true)}
              className="px-4 py-2.5 rounded-xl bg-brand-500 hover:bg-brand-400 text-slate-950 font-bold text-xs font-mono flex items-center space-x-2 self-start md:self-auto cursor-pointer"
            >
              <Lock className="w-3.5 h-3.5" />
              <span>Sign In to Run Synthesis</span>
            </button>
          )}
        </div>

        {errorBanner && (
          <div className="p-4 rounded-xl bg-rose-950/60 border border-rose-500/40 text-rose-200 text-xs font-mono flex items-center justify-between gap-3">
            <div className="flex items-center space-x-2.5">
              <AlertTriangle className="w-4 h-4 text-rose-400 shrink-0" />
              <span>{errorBanner}</span>
            </div>
            <button
              onClick={() => setErrorBanner(null)}
              className="px-2 py-1 rounded bg-rose-900/60 hover:bg-rose-800/80 text-rose-100 cursor-pointer"
            >
              Dismiss
            </button>
          </div>
        )}

        {/* Executive KPI Metric Cards */}
        <MetricCards
          evaluation={evaluation}
          targetEpsilon={config.epsilon}
          syntheticRows={twinData ? twinData.total_records : 0}
        />

        {/* Ingestion & Dataset Selection Panel */}
        <DatasetPanel
          datasets={datasets}
          selectedDatasetId={selectedDatasetId}
          onSelectDataset={handleSelectDataset}
          datasetPreview={datasetPreview}
          onUploadFile={handleUploadFile}
          onStartSynthesis={handleStartSynthesis}
          isTraining={isTraining}
          targetEpsilon={config.epsilon}
        />

        {/* Live Training Telemetry Monitor */}
        <TrainingMonitor
          isTraining={isTraining}
          history={trainingHistory}
          totalEpochs={config.epochs}
          targetEpsilon={config.epsilon}
        />

        {/* Deep Analysis & Audit Section with Tabs */}
        <div className="space-y-4">
          <div className="flex items-center justify-between border-b border-slate-800 pb-3">
            <div className="flex space-x-2 font-mono text-xs">
              <button
                onClick={() => setActiveTab('twin')}
                className={`flex items-center space-x-2 px-4 py-2 rounded-xl transition-all ${
                  activeTab === 'twin'
                    ? 'bg-brand-500/10 text-brand-300 border border-brand-500/40 font-bold'
                    : 'text-slate-400 hover:text-slate-200 hover:bg-slate-900'
                }`}
              >
                <Database className="w-4 h-4" />
                <span>Database Twin Explorer</span>
              </button>

              <button
                onClick={() => setActiveTab('utility')}
                className={`flex items-center space-x-2 px-4 py-2 rounded-xl transition-all ${
                  activeTab === 'utility'
                    ? 'bg-cyan-500/10 text-cyan-300 border border-cyan-500/40 font-bold'
                    : 'text-slate-400 hover:text-slate-200 hover:bg-slate-900'
                }`}
              >
                <BarChart3 className="w-4 h-4" />
                <span>Statistical Utility & Wasserstein Fidelity</span>
              </button>

              <button
                onClick={() => setActiveTab('privacy')}
                className={`flex items-center space-x-2 px-4 py-2 rounded-xl transition-all ${
                  activeTab === 'privacy'
                    ? 'bg-purple-500/10 text-purple-300 border border-purple-500/40 font-bold'
                    : 'text-slate-400 hover:text-slate-200 hover:bg-slate-900'
                }`}
              >
                <ShieldCheck className="w-4 h-4" />
                <span>Differential Privacy & DCR Audit</span>
              </button>
            </div>
          </div>

          {/* Active Tab Content */}
          {activeTab === 'twin' && (
            <TwinDataExplorer
              twinData={twinData}
              onPageChange={handlePageChange}
              isLoading={isTableLoading}
            />
          )}

          {activeTab === 'utility' && evaluation && <UtilityReport evaluation={evaluation} />}

          {activeTab === 'privacy' && evaluation && (
            <PrivacyAudit
              evaluation={evaluation}
              onOpenCompliance={() => setIsComplianceOpen(true)}
            />
          )}
        </div>
      </main>

      {/* Enterprise Footer */}
      <footer className="mt-16 border-t border-slate-800/80 bg-slate-950/60 py-8 text-xs text-slate-500 font-mono">
        <div className="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 flex flex-col sm:flex-row items-center justify-between gap-4">
          <div className="flex items-center space-x-2">
            <span className="font-bold text-slate-300">SynthEthic Platform</span>
            <span>•</span>
            <span>Privacy-by-Design Data Engineering</span>
          </div>
          <div className="flex items-center space-x-6">
            <span>Differential Privacy (RDP)</span>
            <span>GDPR Art. 25 & HIPAA Compliant</span>
            <span>WGAN-GP Tensor Engine</span>
          </div>
        </div>
      </footer>

      {/* Modals */}
      <AuthModal
        isOpen={isAuthOpen}
        onClose={() => setIsAuthOpen(false)}
        onLoginSuccess={handleLoginSuccess}
      />

      <HyperparamsModal
        isOpen={isConfigOpen}
        onClose={() => setIsConfigOpen(false)}
        config={config}
        onChangeConfig={setConfig}
      />

      <ExportModal
        isOpen={isExportOpen}
        onClose={() => setIsExportOpen(false)}
        jobId={activeJobId}
        totalRecords={twinData?.total_records}
      />

      <ComplianceModal
        isOpen={isComplianceOpen}
        onClose={() => setIsComplianceOpen(false)}
        jobId={activeJobId}
      />
    </div>
  );
};
