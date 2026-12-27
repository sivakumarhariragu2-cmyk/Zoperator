import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { apiClient, ApiError } from '../../services/api';
import type { DocumentDetail, DocumentSummary } from '../../types/zoperator';
import { DocumentIntelligenceView } from './DocumentIntelligenceView';

const mockPushToast = vi.fn();

vi.mock('../../context/OperatorContext', () => ({
  useOperator: () => ({
    pushToast: mockPushToast,
    systemHealth: { status: 'connected', lastCheckedAt: '2026-12-25T00:00:00Z' },
  }),
}));

const sampleDocSummary: DocumentSummary = {
  id: 'doc-1',
  originalFilename: 'report.pdf',
  fileType: 'pdf',
  mimeType: 'application/pdf',
  sizeBytes: 1024,
  sha256: 'abc123def4567890abc123def4567890',
  pageCount: 2,
  status: 'extracted',
  hasEdits: false,
  createdAt: '2026-12-25T00:00:00Z',
  updatedAt: '2026-12-25T00:00:00Z',
};

const sampleDocDetail: DocumentDetail = {
  ...sampleDocSummary,
  extracted: {
    pages: [
      {
        pageNumber: 1,
        title: 'Page 1',
        text: 'Original page 1 text',
        headings: ['Report'],
        tables: [
          {
            name: 'Metrics',
            pageNumber: 1,
            headers: ['Item', 'Value'],
            rows: [['Revenue', '100']],
          },
        ],
        ocrUsed: false,
      },
      {
        pageNumber: 2,
        title: 'Page 2',
        text: 'Original page 2 text',
        headings: [],
        tables: [],
        ocrUsed: false,
      },
    ],
    headings: ['Report'],
    tables: [],
    ocrUsed: false,
    warnings: [],
  },
  edited: null,
};

describe('DocumentIntelligenceView', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    mockPushToast.mockClear();
  });

  afterEach(() => {
    cleanup();
  });

  it('uploads via FormData, edits text/table, saves, exports, analyzes, chats, and compares', async () => {
    const doc2: DocumentSummary = {
      ...sampleDocSummary,
      id: 'doc-2',
      originalFilename: 'v2.docx',
      fileType: 'docx',
      pageCount: 1,
    };

    vi.spyOn(apiClient, 'listDocuments').mockResolvedValue([sampleDocSummary, doc2]);
    vi.spyOn(apiClient, 'uploadDocument').mockResolvedValue(sampleDocDetail);
    vi.spyOn(apiClient, 'getDocument').mockResolvedValue(sampleDocDetail);
    const editSpy = vi.spyOn(apiClient, 'editDocument').mockResolvedValue({
      ...sampleDocDetail,
      hasEdits: true,
      edited: {
        ...sampleDocDetail.extracted!,
        pages: [
          {
            ...sampleDocDetail.extracted!.pages[0],
            text: 'Updated page 1 text',
          },
          sampleDocDetail.extracted!.pages[1],
        ],
      },
    });
    const exportSpy = vi.spyOn(apiClient, 'exportDocument').mockResolvedValue({
      blob: new Blob(['Updated page 1 text'], { type: 'text/plain' }),
      filename: 'report_edited.txt',
    });
    vi.spyOn(apiClient, 'analyzeDocument').mockResolvedValue({
      documentId: 'doc-1',
      mode: 'summarize',
      summary: 'Grounded summary of report.',
      keyPoints: ['Revenue 100'],
      citations: [{ pageNumber: 1, excerpt: 'Original page 1' }],
      pagesAnalyzed: [1],
      totalChunks: 2,
      chunksUsed: 2,
      provider: 'gemini',
      model: 'gemini-3.5-flash-lite',
    });
    vi.spyOn(apiClient, 'chatWithDocument').mockResolvedValue({
      documentId: 'doc-1',
      question: 'What is revenue?',
      answer: 'Revenue is 100.',
      grounded: true,
      insufficientContext: false,
      citations: [{ pageNumber: 1, excerpt: 'Revenue | 100' }],
      pagesConsulted: [1],
      totalChunks: 2,
      chunksUsed: 1,
      provider: 'gemini',
      model: 'gemini-3.5-flash-lite',
    });
    vi.spyOn(apiClient, 'compareDocuments').mockResolvedValue({
      docIdA: 'doc-1',
      docIdB: 'doc-2',
      filenameA: 'report.pdf',
      filenameB: 'v2.docx',
      additionsCount: 1,
      removalsCount: 0,
      modificationsCount: 1,
      diffs: [{ changeType: 'added', location: 'Page 1', after: 'New clause' }],
      aiSummary: 'Added a new clause on Page 1.',
      keyChanges: ['Added new clause'],
      provider: 'gemini',
      model: 'gemini-3.5-flash-lite',
    });

    // Stub URL.createObjectURL & revokeObjectURL for export download
    vi.stubGlobal('URL', {
      ...URL,
      createObjectURL: vi.fn(() => 'blob:mock'),
      revokeObjectURL: vi.fn(),
    });
    Element.prototype.scrollIntoView = vi.fn();

    render(<DocumentIntelligenceView />);

    await waitFor(() => {
      expect(screen.getByText('report.pdf')).toBeInTheDocument();
    });

    // Upload file
    const fileInput = screen.getByLabelText('Upload document file') as HTMLInputElement;
    const pdfFile = new File(['%PDF-1.4'], 'report.pdf', { type: 'application/pdf' });
    fireEvent.change(fileInput, { target: { files: [pdfFile] } });

    await waitFor(() => {
      expect(screen.getByLabelText('Document page content')).toHaveValue('Original page 1 text');
    });

    // Edit text and save
    fireEvent.change(screen.getByLabelText('Document page content'), {
      target: { value: 'Updated page 1 text' },
    });
    fireEvent.click(screen.getByRole('button', { name: /save edits/i }));
    await waitFor(() => {
      expect(editSpy).toHaveBeenCalledTimes(1);
    });

    // Export TXT
    fireEvent.click(screen.getByRole('button', { name: /^txt$/i }));
    await waitFor(() => {
      expect(exportSpy).toHaveBeenCalledWith('doc-1', 'txt');
    });

    // AI Summary
    fireEvent.click(screen.getByRole('button', { name: 'Summary' }));
    await waitFor(() => {
      expect(screen.getByText('Grounded summary of report.')).toBeInTheDocument();
    });

    // Chat
    fireEvent.click(screen.getByRole('button', { name: 'Chat' }));
    fireEvent.change(screen.getByLabelText('Document chat question'), {
      target: { value: 'What is revenue?' },
    });
    fireEvent.click(screen.getByLabelText('Ask document'));
    await waitFor(() => {
      expect(screen.getByText('Revenue is 100.')).toBeInTheDocument();
    });

    // Compare
    fireEvent.click(screen.getByRole('button', { name: 'Compare' }));
    fireEvent.click(screen.getByRole('button', { name: 'Compare Documents' }));
    await waitFor(() => {
      expect(screen.getByText('Added a new clause on Page 1.')).toBeInTheDocument();
    });
  });

  it('displays upload error banner when backend rejects unsupported or scanned file', async () => {
    vi.spyOn(apiClient, 'listDocuments').mockResolvedValue([]);
    vi.spyOn(apiClient, 'uploadDocument').mockRejectedValue(
      new ApiError('Upload failed (422)', 422, 'Unsupported file type')
    );

    render(<DocumentIntelligenceView />);
    const fileInput = screen.getByLabelText('Upload document file') as HTMLInputElement;
    const badFile = new File(['MZ'], 'bad.exe', { type: 'application/octet-stream' });
    fireEvent.change(fileInput, { target: { files: [badFile] } });

    await waitFor(() => {
      expect(screen.getByText('Unsupported file type')).toBeInTheDocument();
    });
  });
});
