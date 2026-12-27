import React, { useMemo, useState } from 'react';
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Database,
  Download,
  ExternalLink,
  FileSpreadsheet,
  FileText,
  Package,
  Table2,
} from 'lucide-react';
import type { StructuredExtractionResult } from '../../types/zoperator';
import { EmptyState } from '../ui/EmptyState';
import { StatusBadge } from '../ui/StatusBadge';

interface StructuredResultsPanelProps {
  structuredResults?: StructuredExtractionResult | null;
  fallbackExtractedData?: unknown[];
  onCopySuccess?: (label: string) => void;
}

function escapeCsvCell(value: unknown): string {
  if (value === null || value === undefined) return '';
  const str = typeof value === 'string' ? value : JSON.stringify(value);
  if (/[",\n\r]/.test(str)) {
    return `"${str.replace(/"/g, '""')}"`;
  }
  return str;
}

function formatIndianNumber(rawNumeric: string): string {
  const cleaned = rawNumeric.replace(/,/g, '').trim();
  const match = /^(\d+)(\.\d+)?$/.exec(cleaned);
  if (!match) return rawNumeric;
  const intPart = match[1];
  const decPart = match[2] ?? '';
  if (intPart.length <= 3) return `${intPart}${decPart}`;
  const lastThree = intPart.slice(-3);
  const rest = intPart.slice(0, -3).replace(/\B(?=(\d{2})+(?!\d))/g, ',');
  return `${rest},${lastThree}${decPart}`;
}

export function formatPriceDisplay(price: unknown, currency: unknown): string | null {
  if (price === null || price === undefined || String(price).trim() === '') return null;
  const p = String(price).trim();
  const c = currency ? String(currency).trim().toUpperCase() : '';
  const isInr = c === 'INR' || p.startsWith('₹');

  if (isInr) {
    const numericPart = p.replace(/^₹\s*/, '');
    const formatted = formatIndianNumber(numericPart);
    return `₹${formatted}`;
  }

  if (c === 'USD' && !p.includes('$')) return `$${p} USD`;
  if (c === 'EUR' && !p.includes('€')) return `€${p} EUR`;
  if (c === 'GBP' && !p.includes('£')) return `£${p} GBP`;
  return c ? `${p} ${c}` : p;
}

function formatFieldLabel(key: string): string {
  return key
    .replace(/_/g, ' ')
    .replace(/([a-z])([A-Z])/g, '$1 $2')
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function getActionLabel(
  recordType: string,
  rec: Record<string, unknown>,
  url: string
): string {
  if (recordType === 'product') return 'View Product';
  if (recordType === 'article') {
    if (rec.url_type === 'discussion') return 'Open Discussion';
    try {
      const parsed = new URL(url);
      if (parsed.hostname.includes('ycombinator.com') && parsed.pathname === '/item') {
        return 'Open Discussion';
      }
    } catch {
      // ignore invalid URL
    }
    return 'Open Article';
  }
  return 'Open Link';
}

interface ArticleGroup {
  sourceKey: string;
  articleTitle: string | null;
  sourceUrl: string | null;
  paragraphs: Array<{ index: number; text: string; raw: Record<string, unknown> }>;
}

export const StructuredResultsPanel: React.FC<StructuredResultsPanelProps> = ({
  structuredResults,
  fallbackExtractedData,
  onCopySuccess,
}) => {
  const [expandedRows, setExpandedRows] = useState<Record<number, boolean>>({});
  const [copiedKey, setCopiedKey] = useState<string | null>(null);

  const normalized = useMemo<StructuredExtractionResult>(() => {
    if (structuredResults && structuredResults.records) {
      return structuredResults;
    }
    const raw = fallbackExtractedData ?? [];
    const records: Array<Record<string, unknown>> = raw.map((item) => {
      if (item && typeof item === 'object' && !Array.isArray(item)) {
        return item as Record<string, unknown>;
      }
      return { value: item };
    });
    return {
      type: 'generic',
      records,
      totalExtracted: records.length,
      requestedCount: null,
      warnings: [],
    };
  }, [fallbackExtractedData, structuredResults]);

  const { type, records, totalExtracted, requestedCount, warnings } = normalized;

  const groupedArticles = useMemo<ArticleGroup[] | null>(() => {
    if (type !== 'article' || records.length <= 1) return null;
    const isSingleSourceParagraphs = records.every((rec) => {
      const src = typeof rec.source === 'string' ? rec.source.trim() : '';
      const url = typeof rec.url === 'string' ? rec.url.trim() : '';
      const hasParagraphSummary =
        typeof rec.summary === 'string' && rec.summary.trim().length > 0;
      return Boolean(src) && (!url || url === src) && hasParagraphSummary;
    });
    if (!isSingleSourceParagraphs) return null;

    const groups = new Map<string, ArticleGroup>();
    records.forEach((rec, idx) => {
      const src = typeof rec.source === 'string' ? rec.source.trim() : 'unknown';
      const titleCandidate =
        typeof rec.article_title === 'string' && rec.article_title.trim()
          ? rec.article_title.trim()
          : typeof rec.headline === 'string' && rec.headline.trim()
          ? rec.headline.trim()
          : null;
      const body =
        typeof rec.summary === 'string' && rec.summary.trim()
          ? rec.summary.trim()
          : String(rec.headline ?? '');

      const existing = groups.get(src);
      if (existing) {
        if (!existing.articleTitle && titleCandidate) {
          existing.articleTitle = titleCandidate;
        }
        existing.paragraphs.push({ index: idx, text: body, raw: rec });
      } else {
        groups.set(src, {
          sourceKey: src,
          articleTitle: titleCandidate,
          sourceUrl: src !== 'unknown' ? src : null,
          paragraphs: [{ index: idx, text: body, raw: rec }],
        });
      }
    });
    return Array.from(groups.values());
  }, [records, type]);

  const copyText = async (text: string, key: string, label: string) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      onCopySuccess?.(label);
      window.setTimeout(() => setCopiedKey(null), 1800);
    } catch {
      // ignore clipboard errors in restricted contexts
    }
  };

  const downloadJson = () => {
    const blob = new Blob([JSON.stringify(normalized, null, 2)], {
      type: 'application/json',
    });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `z-operator-${type}-results.json`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const downloadCsv = () => {
    if (records.length === 0) return;
    const headers = Array.from(
      records.reduce((set, rec) => {
        Object.keys(rec).forEach((k) => set.add(k));
        return set;
      }, new Set<string>())
    );
    const lines = [
      headers.map(escapeCsvCell).join(','),
      ...records.map((rec) => headers.map((h) => escapeCsvCell(rec[h])).join(',')),
    ];
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `z-operator-${type}-results.csv`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const toggleExpand = (idx: number) => {
    setExpandedRows((prev) => ({ ...prev, [idx]: !prev[idx] }));
  };

  const countMismatch =
    requestedCount !== null &&
    requestedCount !== undefined &&
    totalExtracted < requestedCount;

  const TypeIcon =
    type === 'product'
      ? Package
      : type === 'article'
      ? FileText
      : type === 'table'
      ? Table2
      : Database;

  if (records.length === 0) {
    return (
      <EmptyState
        compact
        icon={Database}
        title="No extracted records"
        description="Structured records extracted by Playwright during execution will appear here."
      />
    );
  }

  const columns = Array.from(
    records.reduce((set, rec) => {
      Object.keys(rec).forEach((k) => set.add(k));
      return set;
    }, new Set<string>())
  );

  return (
    <div className="space-y-4">
      {/* Summary & Export Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <span className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-semibold uppercase tracking-wider text-emerald-300">
            <TypeIcon className="h-3.5 w-3.5" />
            {type.replace('_', ' ')}
          </span>
          <StatusBadge
            label={
              requestedCount !== null && requestedCount !== undefined
                ? `Extracted ${totalExtracted} / ${requestedCount} requested`
                : `${totalExtracted} record${totalExtracted === 1 ? '' : 's'}`
            }
            tone={countMismatch ? 'amber' : 'emerald'}
          />
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            onClick={() =>
              void copyText(JSON.stringify(records, null, 2), 'all', 'All records copied')
            }
            className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1.5 text-[11px] font-medium text-zinc-200 transition-colors hover:bg-white/[0.08]"
          >
            {copiedKey === 'all' ? (
              <Check className="h-3 w-3 text-emerald-400" />
            ) : (
              <Copy className="h-3 w-3" />
            )}
            Copy All
          </button>
          <button
            type="button"
            onClick={downloadJson}
            className="inline-flex items-center gap-1 rounded-lg border border-white/10 bg-white/[0.03] px-2.5 py-1.5 text-[11px] font-medium text-zinc-200 transition-colors hover:bg-white/[0.08]"
          >
            <Download className="h-3 w-3" />
            JSON
          </button>
          <button
            type="button"
            onClick={downloadCsv}
            className="inline-flex items-center gap-1 rounded-lg border border-emerald-500/25 bg-emerald-500/10 px-2.5 py-1.5 text-[11px] font-medium text-emerald-200 transition-colors hover:bg-emerald-500/20"
          >
            <FileSpreadsheet className="h-3 w-3" />
            CSV
          </button>
        </div>
      </div>

      {/* Extraction Warnings */}
      {warnings.length > 0 && (
        <div className="rounded-xl border border-amber-400/30 bg-amber-400/[0.06] p-3">
          <div className="flex items-center gap-2 text-[11px] font-semibold text-amber-200">
            <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
            Extraction Warnings ({warnings.length})
          </div>
          <ul className="mt-1.5 space-y-1 text-[11px] text-amber-100/80">
            {warnings.map((w, i) => (
              <li key={i}>• {w}</li>
            ))}
          </ul>
        </div>
      )}

      {/* Dynamic Presentation by Record Type */}
      {type === 'table' ? (
        <div className="overflow-x-auto rounded-xl border border-white/[0.08] bg-black/35">
          <table className="w-full text-left text-xs">
            <thead className="border-b border-white/[0.07] bg-white/[0.03] text-[11px] uppercase tracking-wider text-zinc-400">
              <tr>
                <th className="px-3 py-2.5 font-mono">#</th>
                {columns.map((col) => (
                  <th key={col} className="px-3 py-2.5 font-semibold">
                    {col}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-white/[0.05]">
              {records.map((rec, idx) => (
                <tr key={idx} className="hover:bg-white/[0.02]">
                  <td className="px-3 py-2.5 font-mono text-zinc-500">{idx + 1}</td>
                  {columns.map((col) => {
                    const val = rec[col];
                    return (
                      <td key={col} className="px-3 py-2.5 text-zinc-200">
                        {val === null || val === undefined ? (
                          <span className="text-zinc-600">—</span>
                        ) : (
                          String(val)
                        )}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : type === 'key_value' ? (
        <div className="divide-y divide-white/[0.06] rounded-xl border border-white/[0.08] bg-black/35">
          {records.map((rec, idx) => (
            <div key={idx} className="flex items-center justify-between gap-4 px-4 py-2.5 text-xs">
              <span className="font-medium text-zinc-400">
                {String(rec.key ?? `Field ${idx + 1}`)}
              </span>
              <span className="font-mono text-zinc-100">
                {rec.value !== null && rec.value !== undefined ? String(rec.value) : '—'}
              </span>
            </div>
          ))}
        </div>
      ) : groupedArticles ? (
        <div className="space-y-3">
          {groupedArticles.map((group, gIdx) => (
            <div
              key={group.sourceKey + gIdx}
              className="rounded-xl border border-white/[0.08] bg-black/35 p-4"
            >
              <div className="flex flex-wrap items-start justify-between gap-3 border-b border-white/[0.07] pb-3">
                <div className="min-w-0 flex-1">
                  {group.articleTitle ? (
                    <h4 className="text-sm font-semibold tracking-tight text-white">
                      {group.articleTitle}
                    </h4>
                  ) : (
                    <h4 className="text-sm font-medium italic text-zinc-400">
                      Untitled Article
                    </h4>
                  )}
                  {group.sourceUrl && (
                    <a
                      href={group.sourceUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      className="mt-1 inline-flex max-w-full items-center gap-1.5 truncate text-[11px] font-medium text-emerald-300 hover:text-emerald-200 hover:underline"
                    >
                      <span className="truncate">{group.sourceUrl}</span>
                      <ExternalLink className="h-3 w-3 shrink-0" />
                    </a>
                  )}
                </div>

                {group.sourceUrl && (
                  <a
                    href={group.sourceUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="inline-flex shrink-0 items-center gap-1 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-[11px] font-medium text-emerald-200 transition-colors hover:bg-emerald-500/20"
                  >
                    Open Article
                    <ExternalLink className="h-3 w-3" />
                  </a>
                )}
              </div>

              <div className="mt-3 space-y-2.5">
                {group.paragraphs.map((para, pIdx) => (
                  <div
                    key={para.index}
                    className="rounded-lg border border-white/[0.05] bg-white/[0.02] p-3"
                  >
                    <div className="mb-1 flex items-center justify-between gap-2">
                      <span className="font-mono text-[10px] font-semibold uppercase tracking-wider text-zinc-400">
                        Paragraph {pIdx + 1}
                      </span>
                      <button
                        type="button"
                        aria-label={`Copy paragraph ${pIdx + 1}`}
                        onClick={() =>
                          void copyText(
                            para.text,
                            `para-${para.index}`,
                            `Paragraph ${pIdx + 1} copied`
                          )
                        }
                        className="rounded-md p-1 text-zinc-400 transition-colors hover:bg-white/[0.08] hover:text-white"
                      >
                        {copiedKey === `para-${para.index}` ? (
                          <Check className="h-3 w-3 text-emerald-400" />
                        ) : (
                          <Copy className="h-3 w-3" />
                        )}
                      </button>
                    </div>
                    <p className="text-xs leading-relaxed text-zinc-200">{para.text}</p>
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      ) : (
        <div className="space-y-2.5">
          {records.map((rec, idx) => {
            const normVals =
              rec.normalized_values && typeof rec.normalized_values === 'object'
                ? (rec.normalized_values as Record<string, unknown>)
                : rec.normalizedValues && typeof rec.normalizedValues === 'object'
                ? (rec.normalizedValues as Record<string, unknown>)
                : undefined;
            const origVals =
              rec.original_values && typeof rec.original_values === 'object'
                ? (rec.original_values as Record<string, unknown>)
                : rec.originalValues && typeof rec.originalValues === 'object'
                ? (rec.originalValues as Record<string, unknown>)
                : undefined;
            const cleanPlainUrl = (raw: unknown): string | null => {
              if (typeof raw !== 'string') return null;
              let s = raw.trim();
              if (!s) return null;
              const md = /^\[[^\]]*\]\(\s*(https?:\/\/[^)\s]+)\s*\)$/i.exec(s);
              if (md) s = md[1].trim();
              return s || null;
            };
            const rawTitleCandidate =
              rec.article_title ??
              rec.title ??
              rec.headline ??
              rec.value ??
              normVals?.title ??
              origVals?.title;
            const rawTitle =
              typeof rawTitleCandidate === 'string' && rawTitleCandidate.trim()
                ? rawTitleCandidate.trim()
                : null;
            const title = rawTitle ?? (type === 'article' ? null : `Record ${idx + 1}`);
            const isLong = Boolean(title && title.length > 110);
            const expanded = Boolean(expandedRows[idx]);
            const displayTitle =
              title && isLong && !expanded ? `${title.slice(0, 110).trim()}…` : title;
            const priceCandidate = rec.price ?? normVals?.price ?? origVals?.price;
            const priceLabel =
              type === 'product' ? formatPriceDisplay(priceCandidate, rec.currency) : null;
            const url =
              cleanPlainUrl(rec.url) ??
              cleanPlainUrl(rec.record_url) ??
              cleanPlainUrl(rec.recordUrl) ??
              cleanPlainUrl(normVals?.url) ??
              cleanPlainUrl(origVals?.url);
            const discussionUrl =
              typeof rec.discussion_url === 'string' && rec.discussion_url.trim()
                ? rec.discussion_url.trim()
                : null;
            const description =
              typeof rec.description === 'string' && rec.description.trim()
                ? rec.description.trim()
                : typeof rec.summary === 'string' && rec.summary.trim()
                ? rec.summary.trim()
                : null;
            const source =
              typeof rec.source === 'string' && rec.source.trim() ? rec.source.trim() : null;

            const extraProductDetails =
              type === 'product'
                ? Object.entries(rec).filter(([key, val]) => {
                    if (
                      key === 'title' ||
                      key === 'price' ||
                      key === 'currency' ||
                      key === 'url' ||
                      key === 'description'
                    ) {
                      return false;
                    }
                    return val !== null && val !== undefined && String(val).trim() !== '';
                  })
                : [];

            const hasExpandableProductContent =
              type === 'product' &&
              (isLong ||
                Boolean(description) ||
                extraProductDetails.length > 0 ||
                Boolean(url));

            const canExpand =
              type === 'product'
                ? hasExpandableProductContent
                : isLong || Boolean(description && description.length > 140);

            return (
              <div
                key={idx}
                className="rounded-xl border border-white/[0.07] bg-black/35 p-3.5 transition-colors hover:border-emerald-500/25"
              >
                <div className="flex items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="inline-flex h-5 min-w-[20px] items-center justify-center rounded-md bg-white/[0.06] px-1.5 font-mono text-[10px] font-semibold text-zinc-300">
                        #{idx + 1}
                      </span>
                      {type === 'product' &&
                        (priceLabel ? (
                          <span className="rounded-md border border-emerald-500/30 bg-emerald-500/12 px-2 py-0.5 font-mono text-xs font-semibold text-emerald-300">
                            {priceLabel}
                          </span>
                        ) : (
                          <span className="rounded-md border border-amber-400/30 bg-amber-400/10 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                            Missing price
                          </span>
                        ))}
                      {type === 'article' && typeof rec.points === 'string' && rec.points.trim() && (
                        <span className="rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-[10px] font-semibold text-emerald-300">
                          {rec.points}
                        </span>
                      )}
                      {type === 'article' && typeof rec.author === 'string' && rec.author.trim() && (
                        <span className="rounded-md border border-white/10 bg-white/[0.04] px-2 py-0.5 font-mono text-[10px] text-zinc-300">
                          by {rec.author}
                        </span>
                      )}
                      {type === 'article' && source && source !== url && source !== rec.listing_url && (
                        <span className="truncate font-mono text-[10px] text-zinc-400">
                          {source}
                        </span>
                      )}
                    </div>

                    {displayTitle ? (
                      <h4
                        className={
                          type === 'article'
                            ? 'mt-2 text-sm font-semibold leading-snug text-white'
                            : 'mt-2 text-xs font-semibold leading-relaxed text-zinc-100'
                        }
                      >
                        {displayTitle}
                      </h4>
                    ) : (
                      <h4 className="mt-2 text-sm font-medium italic text-zinc-400">
                        Untitled Article
                      </h4>
                    )}

                    {description && (!expanded || type !== 'product') && (
                      <p className="mt-1.5 text-[11px] leading-relaxed text-zinc-400">
                        {expanded || description.length <= 140
                          ? description
                          : `${description.slice(0, 140).trim()}…`}
                      </p>
                    )}

                    {expanded && type === 'product' && (
                      <div className="mt-3 space-y-2 rounded-lg border border-white/[0.07] bg-white/[0.02] p-3 text-[11px]">
                        {description && (
                          <div>
                            <span className="font-semibold text-zinc-400">Description: </span>
                            <span className="text-zinc-200">{description}</span>
                          </div>
                        )}
                        {extraProductDetails.map(([key, val]) => {
                          const formattedVal =
                            key.toLowerCase().includes('price')
                              ? formatPriceDisplay(val, rec.currency) ?? String(val)
                              : typeof val === 'object'
                              ? JSON.stringify(val)
                              : String(val);
                          return (
                            <div key={key}>
                              <span className="font-semibold text-zinc-400">
                                {formatFieldLabel(key)}:{' '}
                              </span>
                              <span className="text-zinc-200">{formattedVal}</span>
                            </div>
                          );
                        })}
                        {url && (
                          <div className="truncate">
                            <span className="font-semibold text-zinc-400">Product URL: </span>
                            <a
                              href={url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="text-emerald-300 hover:underline"
                            >
                              {url}
                            </a>
                          </div>
                        )}
                      </div>
                    )}

                    <div className="mt-2.5 flex flex-wrap items-center gap-3">
                      {url ? (
                        <a
                          href={url}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-300 hover:text-emerald-200 hover:underline"
                        >
                          {getActionLabel(type, rec, url)}
                          <ExternalLink className="h-3 w-3" />
                        </a>
                      ) : (
                        <span className="text-[11px] text-zinc-500">No URL available</span>
                      )}

                      {discussionUrl && (
                        <a
                          href={discussionUrl}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="inline-flex items-center gap-1 text-[11px] font-medium text-zinc-400 hover:text-zinc-200 hover:underline"
                        >
                          Discussion
                          <ExternalLink className="h-3 w-3" />
                        </a>
                      )}

                      {canExpand && (
                        <button
                          type="button"
                          onClick={() => toggleExpand(idx)}
                          className="inline-flex items-center gap-1 text-[11px] font-medium text-zinc-400 hover:text-zinc-200"
                        >
                          {expanded ? (
                            <>
                              Show less <ChevronUp className="h-3 w-3" />
                            </>
                          ) : (
                            <>
                              {type === 'product' ? 'Show Full Details' : 'Expand'}{' '}
                              <ChevronDown className="h-3 w-3" />
                            </>
                          )}
                        </button>
                      )}
                    </div>
                  </div>

                  <button
                    type="button"
                    aria-label={`Copy record ${idx + 1}`}
                    onClick={() =>
                      void copyText(
                        JSON.stringify(rec, null, 2),
                        `row-${idx}`,
                        `Record #${idx + 1} copied`
                      )
                    }
                    className="shrink-0 rounded-lg border border-white/[0.07] bg-white/[0.03] p-1.5 text-zinc-400 transition-colors hover:bg-white/[0.08] hover:text-white"
                  >
                    {copiedKey === `row-${idx}` ? (
                      <Check className="h-3.5 w-3.5 text-emerald-400" />
                    ) : (
                      <Copy className="h-3.5 w-3.5" />
                    )}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
