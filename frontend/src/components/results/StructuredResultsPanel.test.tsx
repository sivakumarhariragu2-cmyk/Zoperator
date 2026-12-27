import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { StructuredResultsPanel } from './StructuredResultsPanel';
import type { StructuredExtractionResult } from '../../types/zoperator';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('StructuredResultsPanel', () => {
  it('renders structured product records with price, currency, description, and clickable URL', () => {
    const data: StructuredExtractionResult = {
      type: 'product',
      totalExtracted: 2,
      requestedCount: 2,
      warnings: [],
      records: [
        {
          title: 'HP Laptop 16',
          price: '39000',
          currency: 'INR',
          url: 'https://example.com/hp16',
          description: '8GB RAM, 512GB SSD',
        },
        {
          title: 'Acer Aspire One',
          price: null,
          currency: null,
          url: null,
          description: null,
        },
      ],
    };

    render(<StructuredResultsPanel structuredResults={data} />);

    expect(screen.getByText('HP Laptop 16')).toBeInTheDocument();
    expect(screen.getByText('₹39,000')).toBeInTheDocument();
    expect(screen.getByText('8GB RAM, 512GB SSD')).toBeInTheDocument();
    expect(screen.getByText('Missing price')).toBeInTheDocument();
    expect(screen.getByText('Extracted 2 / 2 requested')).toBeInTheDocument();

    const link = screen.getByRole('link', { name: /view product/i });
    expect(link).toHaveAttribute('href', 'https://example.com/hp16');
  });

  it('renders article records with headline, source, summary, and URL', () => {
    const data: StructuredExtractionResult = {
      type: 'article',
      totalExtracted: 1,
      requestedCount: 1,
      warnings: [],
      records: [
        {
          headline: 'Universal Browser Engine Released',
          source: 'https://news.ycombinator.com',
          summary: 'Structured extraction now pairs fields reliably.',
          url: 'https://news.ycombinator.com/item?id=1',
        },
      ],
    };

    render(<StructuredResultsPanel structuredResults={data} />);

    expect(screen.getByText('Universal Browser Engine Released')).toBeInTheDocument();
    expect(screen.getByText('https://news.ycombinator.com')).toBeInTheDocument();
    expect(screen.getByText('Structured extraction now pairs fields reliably.')).toBeInTheDocument();
  });

  it('renders table records with dynamic headers and null placeholders', () => {
    const data: StructuredExtractionResult = {
      type: 'table',
      totalExtracted: 2,
      requestedCount: null,
      warnings: [],
      records: [
        { City: 'Bengaluru', Temp: '26C' },
        { City: 'Delhi', Temp: null },
      ],
    };

    render(<StructuredResultsPanel structuredResults={data} />);

    expect(screen.getByRole('table')).toBeInTheDocument();
    expect(screen.getByText('Bengaluru')).toBeInTheDocument();
    expect(screen.getByText('26C')).toBeInTheDocument();
    expect(screen.getByText('—')).toBeInTheDocument();
  });

  it('handles empty extraction cleanly', () => {
    render(
      <StructuredResultsPanel
        structuredResults={{
          type: 'generic',
          records: [],
          totalExtracted: 0,
          requestedCount: null,
          warnings: [],
        }}
      />
    );

    expect(screen.getByText('No extracted records')).toBeInTheDocument();
  });

  it('displays partial extraction count mismatch and warnings', () => {
    const data: StructuredExtractionResult = {
      type: 'product',
      totalExtracted: 1,
      requestedCount: 5,
      warnings: ['Requested 5 records, but only 1 were extracted.'],
      records: [
        { title: 'Only One Product', price: '199.00', currency: 'USD', url: null, description: null },
      ],
    };

    render(<StructuredResultsPanel structuredResults={data} />);

    expect(screen.getByText('Extracted 1 / 5 requested')).toBeInTheDocument();
    expect(screen.getByText('Extraction Warnings (1)')).toBeInTheDocument();
    expect(
      screen.getByText('• Requested 5 records, but only 1 were extracted.')
    ).toBeInTheDocument();
  });

  it('supports copy and JSON/CSV export actions', () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    const createObjectURL = vi.fn().mockReturnValue('blob:mock-url');
    const revokeObjectURL = vi.fn();
    URL.createObjectURL = createObjectURL;
    URL.revokeObjectURL = revokeObjectURL;
    const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});

    const data: StructuredExtractionResult = {
      type: 'product',
      totalExtracted: 1,
      requestedCount: 1,
      warnings: [],
      records: [
        { title: 'Laptop A', price: '50000', currency: 'INR', url: 'https://a.test', description: null },
      ],
    };

    const onCopySuccess = vi.fn();
    render(<StructuredResultsPanel structuredResults={data} onCopySuccess={onCopySuccess} />);

    fireEvent.click(screen.getByRole('button', { name: /copy all/i }));
    expect(writeText).toHaveBeenCalledTimes(1);

    fireEvent.click(screen.getByRole('button', { name: 'JSON' }));
    fireEvent.click(screen.getByRole('button', { name: 'CSV' }));
    expect(createObjectURL).toHaveBeenCalledTimes(2);
    expect(clickSpy).toHaveBeenCalledTimes(2);
  });

  it('formats INR with Indian grouping without altering non-INR currencies and expands full product details', () => {
    const data: StructuredExtractionResult = {
      type: 'product',
      totalExtracted: 2,
      requestedCount: 2,
      warnings: [],
      records: [
        {
          title: 'Workstation Laptop Pro',
          price: '1250000.50',
          currency: 'INR',
          original_price: '1400000',
          specifications: '64GB RAM, 2TB NVMe',
          ratings: '4.7 / 5',
          availability: 'In Stock',
          url: 'https://example.com/workstation',
          description: 'High-performance workstation for ML workloads.',
        },
        {
          title: 'US Keyboard',
          price: '1250.99',
          currency: 'USD',
          url: 'https://example.com/kbd',
          description: null,
        },
      ],
    };

    render(<StructuredResultsPanel structuredResults={data} />);

    expect(screen.getByText('₹12,50,000.50')).toBeInTheDocument();
    expect(screen.getByText('$1250.99 USD')).toBeInTheDocument();

    // Expand first product full details
    fireEvent.click(screen.getAllByRole('button', { name: /show full details/i })[0]);
    expect(screen.getByText('64GB RAM, 2TB NVMe')).toBeInTheDocument();
    expect(screen.getByText('4.7 / 5')).toBeInTheDocument();
    expect(screen.getByText('In Stock')).toBeInTheDocument();
    expect(screen.getByText('₹14,00,000')).toBeInTheDocument();
  });

  it('groups multi-paragraph articles under a single prominent title and source URL, and labels HN links contextually', () => {
    const wikiData: StructuredExtractionResult = {
      type: 'article',
      totalExtracted: 2,
      requestedCount: 2,
      warnings: [],
      records: [
        {
          article_title: 'Artificial intelligence',
          headline: 'Artificial intelligence',
          source: 'https://en.wikipedia.org/wiki/Artificial_intelligence',
          summary: 'First paragraph about AI.',
          url: 'https://en.wikipedia.org/wiki/Artificial_intelligence',
        },
        {
          article_title: 'Artificial intelligence',
          headline: 'Artificial intelligence',
          source: 'https://en.wikipedia.org/wiki/Artificial_intelligence',
          summary: 'Second paragraph about AI applications.',
          url: 'https://en.wikipedia.org/wiki/Artificial_intelligence',
        },
      ],
    };

    const { rerender } = render(<StructuredResultsPanel structuredResults={wikiData} />);
    expect(screen.getByText('Artificial intelligence')).toBeInTheDocument();
    expect(screen.getByText('Extracted 2 / 2 requested')).toBeInTheDocument();
    expect(screen.queryByText(/extraction warnings/i)).not.toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: /open article/i })).toHaveLength(1);
    expect(screen.getByText('Paragraph 1')).toBeInTheDocument();
    expect(screen.getByText('Paragraph 2')).toBeInTheDocument();

    const hnData: StructuredExtractionResult = {
      type: 'article',
      totalExtracted: 2,
      requestedCount: 2,
      warnings: [],
      records: [
        {
          headline: 'External Story Title',
          source: 'https://news.ycombinator.com/',
          summary: null,
          url: 'https://external.example.org/post',
        },
        {
          headline: 'Ask HN: Best local tools?',
          source: 'https://news.ycombinator.com/',
          summary: null,
          url: 'https://news.ycombinator.com/item?id=99999',
          url_type: 'discussion',
        },
      ],
    };

    rerender(<StructuredResultsPanel structuredResults={hnData} />);
    expect(screen.getByRole('link', { name: /open article/i })).toHaveAttribute(
      'href',
      'https://external.example.org/post'
    );
    expect(screen.getByRole('link', { name: /open discussion/i })).toHaveAttribute(
      'href',
      'https://news.ycombinator.com/item?id=99999'
    );
  });

  it('displays Cross-Website product URLs from record_url and normalized_values without Markdown wrappers', () => {
    const cwData: StructuredExtractionResult = {
      type: 'product',
      totalExtracted: 2,
      warnings: [],
      records: [
        {
          website_label: 'amazon.in',
          record_url: 'https://www.amazon.in/dp/B0CS5Z1234',
          normalized_values: {
            title: 'Samsung Galaxy S24 5G (Onyx Black, 256 GB)',
            price: '₹72,999',
            url: 'https://www.amazon.in/dp/B0CS5Z1234',
          },
        },
        {
          website_label: 'flipkart.com',
          recordUrl: '[Flipkart](https://www.flipkart.com/samsung-galaxy-s24/p/itm3)',
          normalizedValues: {
            title: 'Samsung Galaxy S24 5G (Onyx Black, 256 GB)',
            price: '₹74,999',
          },
        },
      ],
    };

    render(<StructuredResultsPanel structuredResults={cwData} />);
    expect(screen.queryByText(/no url available/i)).not.toBeInTheDocument();
    const links = screen.getAllByRole('link', { name: /view product/i });
    expect(links).toHaveLength(2);
    expect(links[0]).toHaveAttribute('href', 'https://www.amazon.in/dp/B0CS5Z1234');
    expect(links[1]).toHaveAttribute(
      'href',
      'https://www.flipkart.com/samsung-galaxy-s24/p/itm3'
    );
  });
});
