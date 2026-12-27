import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  Download,
  FileDiff,
  FileText,
  Loader2,
  MessageSquare,
  Save,
  Send,
  Sparkles,
  Trash2,
  Upload,
} from 'lucide-react';
import { useOperator } from '../../context/OperatorContext';
import { ApiError, apiClient } from '../../services/api';
import type {
  DocumentAnalysisMode,
  DocumentAnalyzeResponse,
  DocumentChatResponse,
  DocumentCompareResponse,
  DocumentDetail,
  DocumentOCRStatus,
  DocumentPage,
  DocumentSummary,
} from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { GlassCard } from '../ui/GlassCard';
import { StatusBadge } from '../ui/StatusBadge';

type RightTab = 'analyze' | 'chat' | 'compare';

interface ChatTurn {
  role: 'user' | 'assistant';
  content: string;
  response?: DocumentChatResponse;
}

const ACCEPTED_EXTENSIONS = '.pdf,.docx,.txt,.csv,.xlsx,.jpg,.jpeg,.png';

function extractErr(err: unknown, fallback: string): string {
  if (err instanceof ApiError) return err.detail || err.message;
  if (err instanceof Error) return err.message;
  return fallback;
}

export const DocumentIntelligenceView: React.FC = () => {
  const { pushToast, systemHealth } = useOperator();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [documents, setDocuments] = useState<DocumentSummary[]>([]);
  const [selectedDoc, setSelectedDoc] = useState<DocumentDetail | null>(null);
  const [selectedPageNum, setSelectedPageNum] = useState<number>(1);
  const [viewSource, setViewSource] = useState<'edited' | 'original'>('edited');

  const [editedPages, setEditedPages] = useState<DocumentPage[]>([]);
  const [dirty, setDirty] = useState(false);

  const [loadingList, setLoadingList] = useState(false);
  const [loadingDoc, setLoadingDoc] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [ocrLang, setOcrLang] = useState<string>('auto');
  const [contentType, setContentType] = useState<'mixed' | 'handwritten' | 'printed'>('mixed');
  const [ocrStatus, setOcrStatus] = useState<DocumentOCRStatus | null>(null);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);

  // Right panel state
  const [rightTab, setRightTab] = useState<RightTab>('analyze');
  const [analyzingMode, setAnalyzingMode] = useState<DocumentAnalysisMode | null>(null);
  const [analysisResult, setAnalysisResult] = useState<DocumentAnalyzeResponse | null>(null);

  const [chatInput, setChatInput] = useState('');
  const [chatBusy, setChatBusy] = useState(false);
  const [chatHistory, setChatHistory] = useState<ChatTurn[]>([]);

  const [compareDocA, setCompareDocA] = useState<string>('');
  const [compareDocB, setCompareDocB] = useState<string>('');
  const [comparing, setComparing] = useState(false);
  const [compareResult, setCompareResult] = useState<DocumentCompareResponse | null>(null);

  const loadDocuments = useCallback(async () => {
    setLoadingList(true);
    try {
      const list = await apiClient.listDocuments();
      setDocuments(list);
      if (list.length >= 2) {
        setCompareDocA((prev) => prev || list[0].id);
        setCompareDocB((prev) => prev || list[1].id);
      } else if (list.length === 1) {
        setCompareDocA((prev) => prev || list[0].id);
      }
    } catch (err) {
      setErrorBanner(extractErr(err, 'Unable to load documents'));
    } finally {
      setLoadingList(false);
    }
  }, []);

  const selectDocument = useCallback(async (docId: string) => {
    setLoadingDoc(true);
    setErrorBanner(null);
    try {
      const detail = await apiClient.getDocument(docId);
      setSelectedDoc(detail);
      const sourcePayload = detail.edited ?? detail.extracted;
      setEditedPages(
        sourcePayload?.pages ? structuredClone(sourcePayload.pages) : []
      );
      setViewSource(detail.edited ? 'edited' : 'original');
      setSelectedPageNum(sourcePayload?.pages?.[0]?.pageNumber ?? 1);
      setDirty(false);
      setAnalysisResult(null);
      setChatHistory([]);
    } catch (err) {
      setErrorBanner(extractErr(err, 'Failed to load document details'));
    } finally {
      setLoadingDoc(false);
    }
  }, []);

  useEffect(() => {
    void loadDocuments();
    void apiClient.getDocumentOcrStatus?.().then(setOcrStatus).catch(() => {});
  }, [loadDocuments]);

  const handleUploadFiles = async (files: FileList | null) => {
    if (!files || files.length === 0) return;
    const file = files[0];
    setUploading(true);
    setErrorBanner(null);
    try {
      const uploaded = await apiClient.uploadDocument(file, ocrLang, contentType);
      await loadDocuments();
      setSelectedDoc(uploaded);
      const pages = (uploaded.edited ?? uploaded.extracted)?.pages ?? [];
      setEditedPages(structuredClone(pages));
      setViewSource('original');
      setSelectedPageNum(pages[0]?.pageNumber ?? 1);
      setDirty(false);
      setAnalysisResult(null);
      setChatHistory([]);
      pushToast({
        title: 'Document Extracted',
        description: `${uploaded.originalFilename} (${uploaded.pageCount} page${uploaded.pageCount === 1 ? '' : 's'})`,
        tone: 'emerald',
      });
    } catch (err) {
      const msg = extractErr(err, 'Document upload failed');
      setErrorBanner(msg);
      pushToast({ title: 'Upload Failed', description: msg, tone: 'rose' });
    } finally {
      setUploading(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const handleDeleteDoc = async (docId: string, name: string) => {
    setErrorBanner(null);
    try {
      await apiClient.deleteDocument(docId);
      setDocuments((prev) => prev.filter((d) => d.id !== docId));
      if (selectedDoc?.id === docId) {
        setSelectedDoc(null);
        setEditedPages([]);
        setAnalysisResult(null);
        setChatHistory([]);
      }
      pushToast({ title: 'Document Deleted', description: name, tone: 'neutral' });
    } catch (err) {
      const msg = extractErr(err, 'Unable to delete document');
      setErrorBanner(msg);
      pushToast({ title: 'Delete Failed', description: msg, tone: 'rose' });
    }
  };

  const activeOriginalPage = useMemo(() => {
    return (
      selectedDoc?.extracted?.pages.find((p) => p.pageNumber === selectedPageNum) ??
      selectedDoc?.extracted?.pages[0] ??
      null
    );
  }, [selectedDoc, selectedPageNum]);

  const activeEditedPage = useMemo(() => {
    return (
      editedPages.find((p) => p.pageNumber === selectedPageNum) ??
      editedPages[0] ??
      null
    );
  }, [editedPages, selectedPageNum]);

  const updatePageText = (text: string) => {
    setEditedPages((prev) =>
      prev.map((p) => (p.pageNumber === selectedPageNum ? { ...p, text } : p))
    );
    setViewSource('edited');
    setDirty(true);
  };

  const updateTableCell = (tableIdx: number, rowIdx: number, colIdx: number, val: string) => {
    setEditedPages((prev) =>
      prev.map((p) => {
        if (p.pageNumber !== selectedPageNum) return p;
        const nextTables = p.tables.map((t, ti) => {
          if (ti !== tableIdx) return t;
          const nextRows = t.rows.map((r, ri) =>
            ri === rowIdx ? r.map((c, ci) => (ci === colIdx ? val : c)) : r
          );
          return { ...t, rows: nextRows };
        });
        return { ...p, tables: nextTables };
      })
    );
    setViewSource('edited');
    setDirty(true);
  };

  const handleSaveEdits = async () => {
    if (!selectedDoc) return;
    setSaving(true);
    setErrorBanner(null);
    try {
      const updated = await apiClient.editDocument(selectedDoc.id, { pages: editedPages });
      setSelectedDoc(updated);
      setEditedPages(structuredClone((updated.edited ?? updated.extracted)?.pages ?? []));
      setDirty(false);
      setViewSource('edited');
      await loadDocuments();
      pushToast({
        title: 'Edits Saved Separately',
        description: 'Original uploaded file remains unchanged.',
        tone: 'emerald',
      });
    } catch (err) {
      const msg = extractErr(err, 'Failed to save edits');
      setErrorBanner(msg);
      pushToast({ title: 'Save Failed', description: msg, tone: 'rose' });
    } finally {
      setSaving(false);
    }
  };

  const handleExport = async (format: 'txt' | 'csv' | 'xlsx' | 'json') => {
    if (!selectedDoc) return;
    setExporting(true);
    setErrorBanner(null);
    try {
      const { blob, filename } = await apiClient.exportDocument(selectedDoc.id, format);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      a.click();
      URL.revokeObjectURL(url);
      pushToast({ title: 'Export Downloaded', description: filename, tone: 'emerald' });
    } catch (err) {
      const msg = extractErr(err, 'Export failed');
      setErrorBanner(msg);
      pushToast({ title: 'Export Failed', description: msg, tone: 'rose' });
    } finally {
      setExporting(false);
    }
  };

  const handleAnalyze = async (mode: DocumentAnalysisMode) => {
    if (!selectedDoc) return;
    setAnalyzingMode(mode);
    setErrorBanner(null);
    try {
      const res = await apiClient.analyzeDocument(selectedDoc.id, {
        mode,
        use_edited: viewSource === 'edited',
      });
      setAnalysisResult(res);
    } catch (err) {
      const msg = extractErr(err, 'AI document analysis failed');
      setErrorBanner(msg);
      pushToast({ title: 'Analysis Failed', description: msg, tone: 'rose' });
    } finally {
      setAnalyzingMode(null);
    }
  };

  const handleSendChat = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!selectedDoc || !chatInput.trim()) return;
    const question = chatInput.trim();
    setChatInput('');
    setChatBusy(true);
    setErrorBanner(null);
    const nextHistory = [...chatHistory, { role: 'user' as const, content: question }];
    setChatHistory(nextHistory);
    try {
      const res = await apiClient.chatWithDocument(selectedDoc.id, {
        question,
        use_edited: viewSource === 'edited',
        history: nextHistory.map((m) => ({ role: m.role, content: m.content })),
      });
      setChatHistory((prev) => [
        ...prev,
        { role: 'assistant', content: res.answer, response: res },
      ]);
    } catch (err) {
      const msg = extractErr(err, 'Document chat failed');
      setErrorBanner(msg);
      pushToast({ title: 'Chat Failed', description: msg, tone: 'rose' });
    } finally {
      setChatBusy(false);
    }
  };

  const handleCompare = async () => {
    if (!compareDocA || !compareDocB) return;
    setComparing(true);
    setErrorBanner(null);
    try {
      const res = await apiClient.compareDocuments({
        doc_id_a: compareDocA,
        doc_id_b: compareDocB,
        use_edited: true,
      });
      setCompareResult(res);
    } catch (err) {
      const msg = extractErr(err, 'Document comparison failed');
      setErrorBanner(msg);
      pushToast({ title: 'Comparison Failed', description: msg, tone: 'rose' });
    } finally {
      setComparing(false);
    }
  };

  const warnings = (selectedDoc?.extracted?.warnings ?? []).filter(Boolean);
  const displayedPage = viewSource === 'original' ? activeOriginalPage : activeEditedPage;

  return (
    <div className="space-y-5">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h1 className="font-display text-2xl font-bold text-white">Document Intelligence</h1>
          <p className="mt-1 text-sm text-zinc-400">
            Upload PDF, DOCX, TXT, CSV, XLSX, or printed/handwritten images for grounded extraction, editing, AI analysis, and comparison.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {ocrStatus && (
            <StatusBadge
              label={
                ocrStatus.primaryProvider === 'sarvam'
                  ? 'OCR: Sarvam AI (Tesseract Fallback)'
                  : ocrStatus.primaryProvider === 'tesseract'
                  ? 'OCR: Tesseract Fallback'
                  : 'OCR: Unavailable'
              }
              tone={ocrStatus.primaryProvider === 'sarvam' ? 'emerald' : 'amber'}
            />
          )}
          {systemHealth.status !== 'connected' && (
            <StatusBadge label="Backend Offline" tone="amber" />
          )}
        </div>
      </div>

      {errorBanner && (
        <div className="flex items-start gap-2.5 rounded-xl border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-xs text-rose-200">
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" />
          <span className="flex-1">{errorBanner}</span>
        </div>
      )}

      {/* Three-panel responsive workspace */}
      <div className="grid gap-5 lg:grid-cols-12">
        {/* LEFT PANEL: Upload, Documents List & Page Navigation */}
        <GlassCard className="lg:col-span-3 p-4 space-y-4">
          <div className="space-y-2.5">
            <div className="space-y-2">
              <div className="flex items-center justify-between">
                <h2 className="font-display text-xs font-semibold uppercase tracking-wider text-zinc-300">
                  Upload Document
                </h2>
              </div>
              <div className="grid grid-cols-2 gap-1.5">
                <select
                  aria-label="OCR Language"
                  value={ocrLang}
                  onChange={(e) => setOcrLang(e.target.value)}
                  className="rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-[11px] text-zinc-200 focus:border-emerald-500/50 focus:outline-none"
                >
                  <option value="auto">Auto / Mixed (Ta+En)</option>
                  <option value="ta-IN">Tamil (ta-IN)</option>
                  <option value="en-IN">English (en-IN)</option>
                </select>
                <select
                  aria-label="Content Type"
                  value={contentType}
                  onChange={(e) =>
                    setContentType(e.target.value as 'mixed' | 'handwritten' | 'printed')
                  }
                  className="rounded-lg border border-white/10 bg-black/40 px-2 py-1 text-[11px] text-zinc-200 focus:border-emerald-500/50 focus:outline-none"
                >
                  <option value="mixed">Mixed</option>
                  <option value="handwritten">Handwritten</option>
                  <option value="printed">Printed</option>
                </select>
              </div>
            </div>

            <input
              ref={fileInputRef}
              type="file"
              accept={ACCEPTED_EXTENSIONS}
              aria-label="Upload document file"
              className="hidden"
              onChange={(e) => void handleUploadFiles(e.target.files)}
            />
            <button
              type="button"
              disabled={uploading}
              onClick={() => fileInputRef.current?.click()}
              className="flex w-full items-center justify-center gap-2 rounded-xl border border-dashed border-emerald-500/35 bg-emerald-500/[0.06] px-3 py-3 text-xs font-semibold text-emerald-200 transition hover:bg-emerald-500/[0.12] disabled:opacity-50"
            >
              {uploading ? (
                <Loader2 className="h-4 w-4 animate-spin text-emerald-400" />
              ) : (
                <Upload className="h-4 w-4 text-emerald-400" />
              )}
              {uploading ? 'Running Sarvam AI / OCR…' : 'Upload File (Max 25 MB)'}
            </button>
            <p className="text-[10px] text-zinc-500">
              PDF, DOCX, TXT, CSV, XLSX, JPG, JPEG, PNG
            </p>
          </div>

          <div className="border-t border-white/[0.06] pt-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-zinc-300">
                Documents ({documents.length})
              </span>
              {loadingList && <Loader2 className="h-3.5 w-3.5 animate-spin text-emerald-400" />}
            </div>

            {documents.length === 0 ? (
              <p className="text-xs text-zinc-500 py-3">No documents uploaded yet.</p>
            ) : (
              <div className="max-h-60 space-y-1.5 overflow-y-auto pr-1">
                {documents.map((doc) => {
                  const active = selectedDoc?.id === doc.id;
                  return (
                    <div
                      key={doc.id}
                      className={`group flex items-center justify-between gap-2 rounded-xl border px-2.5 py-2 text-xs transition ${
                        active
                          ? 'border-emerald-500/40 bg-emerald-500/12 text-white'
                          : 'border-white/[0.06] bg-white/[0.02] text-zinc-300 hover:bg-white/[0.05]'
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() => void selectDocument(doc.id)}
                        className="min-w-0 flex-1 text-left"
                      >
                        <div className="truncate font-medium">{doc.originalFilename}</div>
                        <div className="mt-0.5 flex items-center gap-1.5 font-mono text-[10px] text-zinc-400">
                          <span className="uppercase">{doc.fileType}</span>
                          <span>· {doc.pageCount}p</span>
                          {doc.hasEdits && (
                            <span className="text-emerald-300">· Edited</span>
                          )}
                        </div>
                      </button>
                      <button
                        type="button"
                        aria-label={`Delete ${doc.originalFilename}`}
                        title="Delete Document"
                        onClick={() => void handleDeleteDoc(doc.id, doc.originalFilename)}
                        className="rounded-lg p-1 text-zinc-500 hover:bg-rose-500/15 hover:text-rose-300"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {selectedDoc && editedPages.length > 0 && (
            <div className="border-t border-white/[0.06] pt-3 space-y-2">
              <span className="text-xs font-semibold text-zinc-300">
                Page Navigation ({editedPages.length})
              </span>
              <div className="max-h-48 space-y-1 overflow-y-auto pr-1">
                {editedPages.map((p) => (
                  <button
                    key={p.pageNumber}
                    type="button"
                    onClick={() => setSelectedPageNum(p.pageNumber)}
                    className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs transition ${
                      selectedPageNum === p.pageNumber
                        ? 'bg-emerald-500/20 text-emerald-200 font-semibold'
                        : 'text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200'
                    }`}
                  >
                    <span className="truncate">
                      Page {p.pageNumber}: {p.title}
                    </span>
                    {p.ocrUsed && (
                      <span className="ml-1 rounded bg-amber-500/15 px-1.5 py-0.5 text-[9px] text-amber-200">
                        OCR
                      </span>
                    )}
                  </button>
                ))}
              </div>
            </div>
          )}
        </GlassCard>

        {/* CENTRE PANEL: Preview, Editable Text & Tables, Save & Export */}
        <GlassCard className="lg:col-span-5 p-4 flex flex-col gap-4">
          {loadingDoc ? (
            <div className="flex flex-1 items-center justify-center py-16 text-xs text-zinc-400">
              <Loader2 className="mr-2 h-4 w-4 animate-spin text-emerald-400" />
              Loading document…
            </div>
          ) : !selectedDoc || !displayedPage ? (
            <EmptyState
              icon={FileText}
              title="Select or upload a document"
              description="Extracted page text, headings, and editable tables will appear here while keeping the original file unchanged."
            />
          ) : (
            <>
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] pb-3">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="truncate font-display text-sm font-semibold text-white">
                      {selectedDoc.originalFilename}
                    </h2>
                    <StatusBadge
                      label={viewSource === 'original' ? 'Original Extracted' : 'Edited Copy'}
                      tone={viewSource === 'original' ? 'neutral' : 'emerald'}
                    />
                    {selectedDoc.extracted?.ocrProvider && (
                      <StatusBadge
                        label={
                          selectedDoc.extracted.ocrProvider === 'sarvam'
                            ? 'Sarvam AI OCR'
                            : 'Tesseract Fallback'
                        }
                        tone={selectedDoc.extracted.ocrProvider === 'sarvam' ? 'emerald' : 'amber'}
                      />
                    )}
                    {dirty && <StatusBadge label="Unsaved" tone="amber" />}
                  </div>
                  <p className="mt-0.5 font-mono text-[10px] text-zinc-500">
                    SHA-256: {selectedDoc.sha256.slice(0, 16)}… · Original preserved
                  </p>
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() =>
                      setViewSource((v) => (v === 'edited' ? 'original' : 'edited'))
                    }
                    className="rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-[11px] font-medium text-zinc-200 hover:bg-white/[0.08]"
                  >
                    {viewSource === 'edited' ? 'View Original' : 'Edit Copy'}
                  </button>
                  <button
                    type="button"
                    disabled={saving || !dirty}
                    onClick={() => void handleSaveEdits()}
                    className="inline-flex items-center gap-1 rounded-lg bg-emerald-500 px-2.5 py-1 text-[11px] font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                  >
                    {saving ? (
                      <Loader2 className="h-3 w-3 animate-spin" />
                    ) : (
                      <Save className="h-3 w-3" />
                    )}
                    Save Edits
                  </button>
                </div>
              </div>

              {warnings.length > 0 && (
                <div className="rounded-lg border border-amber-500/25 bg-amber-500/[0.06] px-3 py-2 text-[11px] text-amber-200">
                  {warnings.join(' ')}
                </div>
              )}

              <div className="space-y-2">
                <label className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
                  Page {displayedPage.pageNumber} Content
                </label>
                <textarea
                  rows={11}
                  readOnly={viewSource === 'original' && Boolean(selectedDoc.edited)}
                  value={displayedPage.text}
                  onChange={(e) => updatePageText(e.target.value)}
                  aria-label="Document page content"
                  className="w-full rounded-xl border border-white/10 bg-black/35 p-3 font-mono text-xs leading-relaxed text-zinc-100 focus:border-emerald-500/50 focus:outline-none"
                />
              </div>

              {displayedPage.tables.length > 0 && (
                <div className="space-y-3">
                  <div className="text-[11px] font-semibold uppercase tracking-wider text-zinc-400">
                    Extracted Tables ({displayedPage.tables.length})
                  </div>
                  {displayedPage.tables.map((tbl, tIdx) => (
                    <div
                      key={`${tbl.name}-${tIdx}`}
                      className="overflow-x-auto rounded-xl border border-white/[0.08] bg-black/30 p-2.5"
                    >
                      <div className="mb-2 text-xs font-semibold text-emerald-300">
                        {tbl.name}
                      </div>
                      <table className="w-full text-left text-[11px]">
                        {tbl.headers.length > 0 && (
                          <thead>
                            <tr className="border-b border-white/10 text-zinc-400">
                              {tbl.headers.map((h, hi) => (
                                <th key={hi} className="px-2 py-1 font-semibold">
                                  {h}
                                </th>
                              ))}
                            </tr>
                          </thead>
                        )}
                        <tbody className="divide-y divide-white/[0.05]">
                          {tbl.rows.map((row, ri) => (
                            <tr key={ri}>
                              {row.map((cell, ci) => (
                                <td key={ci} className="p-1">
                                  <input
                                    type="text"
                                    value={cell === null || cell === undefined ? '' : String(cell)}
                                    readOnly={viewSource === 'original' && Boolean(selectedDoc.edited)}
                                    onChange={(e) =>
                                      updateTableCell(tIdx, ri, ci, e.target.value)
                                    }
                                    aria-label={`Table ${tbl.name} row ${ri + 1} col ${ci + 1}`}
                                    className="w-full rounded border border-white/[0.06] bg-white/[0.02] px-1.5 py-1 text-[11px] text-zinc-100 focus:border-emerald-500/50 focus:outline-none"
                                  />
                                </td>
                              ))}
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ))}
                </div>
              )}

              <div className="flex flex-wrap items-center justify-between gap-2 border-t border-white/[0.06] pt-3">
                <span className="text-[11px] text-zinc-400">Export Edited Output:</span>
                <div className="flex flex-wrap gap-1.5">
                  {(['txt', 'csv', 'xlsx', 'json'] as const).map((fmt) => (
                    <button
                      key={fmt}
                      type="button"
                      disabled={exporting}
                      onClick={() => void handleExport(fmt)}
                      className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1 text-[11px] font-medium uppercase text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
                    >
                      <Download className="h-3 w-3 text-emerald-400" />
                      {fmt}
                    </button>
                  ))}
                </div>
              </div>
            </>
          )}
        </GlassCard>

        {/* RIGHT PANEL: AI Analysis, Document Chat & Comparison */}
        <GlassCard className="lg:col-span-4 p-4 flex flex-col gap-4">
          <div className="flex items-center gap-1.5 border-b border-white/[0.06] pb-3">
            {(
              [
                { id: 'analyze', label: 'AI Analysis', icon: Sparkles },
                { id: 'chat', label: 'Chat', icon: MessageSquare },
                { id: 'compare', label: 'Compare', icon: FileDiff },
              ] as const
            ).map((tab) => {
              const Icon = tab.icon;
              const active = rightTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setRightTab(tab.id)}
                  className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
                    active
                      ? 'bg-emerald-500/20 text-emerald-200 border border-emerald-500/30'
                      : 'text-zinc-400 hover:bg-white/[0.04] hover:text-zinc-200'
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" />
                  {tab.label}
                </button>
              );
            })}
          </div>

          {rightTab === 'analyze' && (
            <div className="space-y-4">
              <div className="grid grid-cols-3 gap-2">
                <button
                  type="button"
                  disabled={!selectedDoc || Boolean(analyzingMode)}
                  onClick={() => void handleAnalyze('summarize')}
                  className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-2 text-xs font-semibold text-emerald-200 hover:bg-emerald-500/20 disabled:opacity-40"
                >
                  {analyzingMode === 'summarize' ? 'Working…' : 'Summary'}
                </button>
                <button
                  type="button"
                  disabled={!selectedDoc || Boolean(analyzingMode)}
                  onClick={() => void handleAnalyze('key_points')}
                  className="rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-2 text-xs font-semibold text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
                >
                  {analyzingMode === 'key_points' ? 'Working…' : 'Key Points'}
                </button>
                <button
                  type="button"
                  disabled={!selectedDoc || Boolean(analyzingMode)}
                  onClick={() => void handleAnalyze('explain')}
                  className="rounded-xl border border-white/10 bg-white/[0.04] px-2.5 py-2 text-xs font-semibold text-zinc-200 hover:bg-white/[0.08] disabled:opacity-40"
                >
                  {analyzingMode === 'explain' ? 'Working…' : 'Explain'}
                </button>
              </div>

              {!analysisResult ? (
                <EmptyState
                  compact
                  icon={BookOpen}
                  title="Grounded AI Insights"
                  description="Select a document and choose Summary, Key Points, or Explain Document."
                />
              ) : (
                <div className="space-y-3 rounded-xl border border-white/[0.07] bg-black/30 p-3.5 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-semibold uppercase text-emerald-300">
                      {analysisResult.mode.replace('_', ' ')}
                    </span>
                    <span className="font-mono text-[10px] text-zinc-400">
                      {analysisResult.provider} · {analysisResult.chunksUsed}/{analysisResult.totalChunks} chunks
                    </span>
                  </div>
                  <p className="leading-relaxed text-zinc-100">{analysisResult.summary}</p>
                  {analysisResult.keyPoints.length > 0 && (
                    <ul className="list-disc space-y-1 pl-4 text-zinc-300">
                      {analysisResult.keyPoints.map((kp, i) => (
                        <li key={i}>{kp}</li>
                      ))}
                    </ul>
                  )}
                  {analysisResult.citations.length > 0 && (
                    <div className="flex flex-wrap gap-1.5 pt-1">
                      {analysisResult.citations.map((c, idx) => (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => setSelectedPageNum(c.pageNumber)}
                          className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] text-emerald-300 hover:bg-emerald-500/20"
                        >
                          Page {c.pageNumber}
                        </button>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          )}

          {rightTab === 'chat' && (
            <div className="flex flex-1 flex-col gap-3">
              <div className="flex-1 space-y-2.5 overflow-y-auto max-h-80 pr-1">
                {chatHistory.length === 0 ? (
                  <EmptyState
                    compact
                    icon={MessageSquare}
                    title="Ask about this document"
                    description="Answers are grounded strictly in extracted text with page citations."
                  />
                ) : (
                  chatHistory.map((turn, idx) => (
                    <div
                      key={idx}
                      className={`rounded-xl border p-3 text-xs ${
                        turn.role === 'user'
                          ? 'border-emerald-500/25 bg-emerald-500/10 text-emerald-100'
                          : 'border-white/[0.08] bg-black/35 text-zinc-200'
                      }`}
                    >
                      <p className="leading-relaxed">{turn.content}</p>
                      {turn.response && (
                        <div className="mt-2 flex flex-wrap items-center gap-1.5">
                          {turn.response.insufficientContext && (
                            <StatusBadge label="Not in document" tone="amber" />
                          )}
                          {turn.response.citations.map((c, ci) => (
                            <button
                              key={ci}
                              type="button"
                              onClick={() => setSelectedPageNum(c.pageNumber)}
                              className="rounded border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-[10px] text-emerald-300"
                            >
                              Page {c.pageNumber}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  ))
                )}
              </div>

              <form onSubmit={(e) => void handleSendChat(e)} className="flex gap-2">
                <input
                  type="text"
                  disabled={!selectedDoc || chatBusy}
                  value={chatInput}
                  onChange={(e) => setChatInput(e.target.value)}
                  placeholder="Ask a question about this document…"
                  aria-label="Document chat question"
                  className="flex-1 rounded-xl border border-white/10 bg-white/[0.04] px-3 py-2 text-xs text-zinc-100 placeholder:text-zinc-500 focus:border-emerald-500/50 focus:outline-none"
                />
                <button
                  type="submit"
                  disabled={!selectedDoc || chatBusy || !chatInput.trim()}
                  aria-label="Ask document"
                  className="inline-flex items-center justify-center rounded-xl bg-emerald-500 px-3 py-2 text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                >
                  {chatBusy ? (
                    <Loader2 className="h-4 w-4 animate-spin" />
                  ) : (
                    <Send className="h-4 w-4" />
                  )}
                </button>
              </form>
            </div>
          )}

          {rightTab === 'compare' && (
            <div className="space-y-3">
              <div className="space-y-2">
                <select
                  aria-label="Document A"
                  value={compareDocA}
                  onChange={(e) => setCompareDocA(e.target.value)}
                  className="w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-zinc-100"
                >
                  <option value="">Select Document A…</option>
                  {documents.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.originalFilename}
                    </option>
                  ))}
                </select>
                <select
                  aria-label="Document B"
                  value={compareDocB}
                  onChange={(e) => setCompareDocB(e.target.value)}
                  className="w-full rounded-xl border border-white/10 bg-black/40 px-3 py-2 text-xs text-zinc-100"
                >
                  <option value="">Select Document B…</option>
                  {documents.map((d) => (
                    <option key={d.id} value={d.id}>
                      {d.originalFilename}
                    </option>
                  ))}
                </select>
                <button
                  type="button"
                  disabled={!compareDocA || !compareDocB || compareDocA === compareDocB || comparing}
                  onClick={() => void handleCompare()}
                  className="w-full rounded-xl bg-emerald-500 px-3 py-2 text-xs font-semibold text-zinc-950 hover:bg-emerald-400 disabled:opacity-40"
                >
                  {comparing ? 'Comparing…' : 'Compare Documents'}
                </button>
              </div>

              {compareResult && (
                <div className="space-y-2.5 rounded-xl border border-white/[0.08] bg-black/30 p-3 text-xs">
                  <div className="flex flex-wrap gap-2 font-mono text-[10px]">
                    <span className="text-emerald-300">+{compareResult.additionsCount} added</span>
                    <span className="text-rose-300">-{compareResult.removalsCount} removed</span>
                    <span className="text-amber-300">~{compareResult.modificationsCount} modified</span>
                  </div>
                  <p className="leading-relaxed text-zinc-100">{compareResult.aiSummary}</p>
                  {compareResult.diffs.slice(0, 8).map((d, idx) => (
                    <div
                      key={idx}
                      className="rounded-lg border border-white/[0.06] bg-white/[0.02] p-2 text-[11px]"
                    >
                      <div className="font-mono text-[10px] uppercase text-zinc-400">
                        {d.location} · {d.changeType}
                      </div>
                      {d.before && <div className="text-rose-300/90">- {d.before}</div>}
                      {d.after && <div className="text-emerald-300/90">+ {d.after}</div>}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </GlassCard>
      </div>
    </div>
  );
};
