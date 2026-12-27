import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { OperatorProvider } from '../../context/OperatorContext';
import { apiClient } from '../../services/api';
import type { CrossWebsiteCompareResponse } from '../../types/zoperator';
import { CrossWebsiteView } from './CrossWebsiteView';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function setupConnected() {
  vi.spyOn(apiClient, 'checkHealth').mockResolvedValue({
    status: 'connected',
    backendVersion: '0.1.0',
    activeWorkers: 0,
    browserPoolAvailable: 1,
    lastCheckedAt: '2026-12-26T17:45:00Z',
  });
  vi.spyOn(apiClient, 'listTasks').mockResolvedValue([]);
  vi.spyOn(apiClient, 'listWorkflows').mockResolvedValue([]);
  vi.spyOn(apiClient, 'listSessions').mockResolvedValue([]);
  vi.spyOn(apiClient, 'getGmailStatus').mockResolvedValue({
    configured: false,
    connected: false,
    email: null,
    scopes: [],
    tokenExpired: false,
    message: null,
  });
}

describe('CrossWebsiteView', () => {
  it('validates inputs, runs multi-website comparison, and renders normalized matrix, conflicts, missing values, and partial success', async () => {
    setupConnected();
    vi.spyOn(apiClient, 'listCrossWebsiteTasks').mockResolvedValue([]);

    const mockResponse: CrossWebsiteCompareResponse = {
      taskId: 'task-cw-1',
      status: 'partial_success',
      report: {
        taskId: 'task-cw-1',
        objective: 'Compare OPPO A78 prices',
        outcome: 'partial_success',
        urls: ['https://www.amazon.in/oppo', 'https://www.flipkart.com/oppo'],
        fields: ['title', 'price', 'ram', 'url'],
        siteResults: [
          {
            websiteUrl: 'https://www.amazon.in/oppo',
            websiteLabel: 'amazon.in',
            status: 'completed',
            durationMs: 420,
            verificationPassed: true,
            verificationDetail: 'Extracted 1 record',
            records: [
              {
                websiteUrl: 'https://www.amazon.in/oppo',
                websiteLabel: 'amazon.in',
                recordUrl: 'https://www.amazon.in/dp/OPPO',
                originalValues: { title: 'OPPO A78', price: '₹15,999', ram: '8GB' },
                normalizedValues: {
                  title: 'OPPO A78',
                  price: '₹15,999',
                  ram: '8 GB',
                  url: 'https://www.amazon.in/dp/OPPO',
                },
                isDuplicate: false,
              },
            ],
          },
          {
            websiteUrl: 'https://www.flipkart.com/oppo',
            websiteLabel: 'flipkart.com',
            status: 'blocked',
            durationMs: 210,
            errorMessage: 'CAPTCHA detected on flipkart.com',
            verificationPassed: false,
            verificationDetail: 'CAPTCHA detected',
            records: [],
          },
        ],
        comparisonRows: [
          {
            field: 'price',
            values: { 'amazon.in': '₹15,999', 'flipkart.com': null },
            originals: { 'amazon.in': '₹15,999', 'flipkart.com': null },
            hasConflict: false,
          },
          {
            field: 'ram',
            values: { 'amazon.in': '8 GB', 'flipkart.com': null },
            originals: { 'amazon.in': '8GB', 'flipkart.com': null },
            hasConflict: false,
          },
        ],
        missingValues: [
          {
            websiteUrl: 'https://www.flipkart.com/oppo',
            websiteLabel: 'flipkart.com',
            field: 'price',
          },
        ],
        conflictingValues: [],
        duplicates: [],
        createdAt: '2026-12-26T17:46:00Z',
      },
      verifications: [
        {
          id: 'ver-cw-1',
          label: 'amazon.in (https://www.amazon.in/oppo)',
          type: 'dom',
          status: 'passed',
          detail: 'Extracted 1 record',
          timestamp: '2026-12-26T17:46:00Z',
        },
      ],
    };

    const compareSpy = vi
      .spyOn(apiClient, 'compareCrossWebsite')
      .mockResolvedValue(mockResponse);

    render(
      <OperatorProvider>
        <CrossWebsiteView />
      </OperatorProvider>
    );

    expect(await screen.findByText('No cross-website comparison yet')).toBeInTheDocument();

    // Validation when < 2 URLs
    fireEvent.change(screen.getByLabelText(/Comparison Objective/i), {
      target: { value: 'Compare OPPO A78 prices' },
    });
    fireEvent.change(screen.getByLabelText('Website URL 1'), {
      target: { value: 'https://www.amazon.in/oppo' },
    });
    fireEvent.click(screen.getByRole('button', { name: /run comparison/i }));
    expect(
      await screen.findByText(/Provide at least 2 website URLs to compare/i)
    ).toBeInTheDocument();
    expect(compareSpy).not.toHaveBeenCalled();

    // Fill second URL and submit
    fireEvent.change(screen.getByLabelText('Website URL 2'), {
      target: { value: 'https://www.flipkart.com/oppo' },
    });
    fireEvent.click(screen.getByRole('button', { name: /run comparison/i }));

    await waitFor(() => {
      expect(compareSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          objective: 'Compare OPPO A78 prices',
          urls: ['https://www.amazon.in/oppo', 'https://www.flipkart.com/oppo'],
        })
      );
    });

    expect(await screen.findByText('PARTIAL SUCCESS')).toBeInTheDocument();
    expect(screen.getByText('CAPTCHA detected on flipkart.com')).toBeInTheDocument();
    expect(screen.getByText('₹15,999')).toBeInTheDocument();
    expect(screen.getByText('8 GB')).toBeInTheDocument();
    expect(screen.getByText('Raw: 8GB')).toBeInTheDocument();
  });

  it('clearly distinguishes completed, not_found, and blocked sites and renders lowest observed price', async () => {
    setupConnected();
    vi.spyOn(apiClient, 'listCrossWebsiteTasks').mockResolvedValue([
      {
        taskId: 'task-cw-3sites',
        status: 'partial_success',
        verifications: [],
        report: {
          taskId: 'task-cw-3sites',
          objective: 'Compare Apple iPhone 15 128GB Black',
          outcome: 'partial_success',
          urls: [
            'https://www.flipkart.com/',
            'https://www.amazon.in/',
            'https://www.croma.com/',
          ],
          fields: ['title', 'price', 'rating', 'url'],
          siteResults: [
            {
              websiteUrl: 'https://www.flipkart.com/',
              websiteLabel: 'flipkart.com',
              status: 'completed',
              verificationPassed: true,
              verificationDetail: 'Extracted 1 record',
              records: [
                {
                  websiteUrl: 'https://www.flipkart.com/',
                  websiteLabel: 'flipkart.com',
                  recordUrl: 'https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm323',
                  originalValues: { title: 'Apple iPhone 15 (Black, 128 GB)', price: '₹69,999' },
                  normalizedValues: {
                    title: 'Apple iPhone 15 (Black, 128 GB)',
                    price: '₹69,999',
                    rating: null,
                    url: 'https://www.flipkart.com/apple-iphone-15-black-128-gb/p/itm323',
                  },
                  isDuplicate: false,
                },
              ],
            },
            {
              websiteUrl: 'https://www.amazon.in/',
              websiteLabel: 'amazon.in',
              status: 'not_found',
              errorMessage: "No matching individual product page found for 'Apple iPhone 15 128GB Black' on amazon.in.",
              verificationPassed: false,
              verificationDetail: 'Not found',
              records: [],
            },
            {
              websiteUrl: 'https://www.croma.com/',
              websiteLabel: 'croma.com',
              status: 'blocked',
              errorMessage: "Access restricted / blocked by retailer ('https://www.croma.com/' returned HTTP 403)",
              verificationPassed: false,
              verificationDetail: 'Blocked',
              records: [],
            },
          ],
          comparisonRows: [
            {
              field: 'price',
              values: { 'flipkart.com': '₹69,999', 'amazon.in': null, 'croma.com': null },
              originals: { 'flipkart.com': '₹69,999', 'amazon.in': null, 'croma.com': null },
              hasConflict: false,
            },
          ],
          missingValues: [{ websiteUrl: 'https://www.flipkart.com/', websiteLabel: 'flipkart.com', field: 'rating' }],
          conflictingValues: [],
          duplicates: [],
          lowestPrice: {
            websiteLabel: 'flipkart.com',
            websiteUrl: 'https://www.flipkart.com/',
            price: '₹69,999',
            numericPrice: 69999,
            validPriceCount: 1,
            isConfirmedCheapestOverall: false,
            label: 'Lowest observed price: ₹69,999 on flipkart.com (only 1 retailer had a valid price; not a confirmed cheapest retailer overall)',
          },
          createdAt: '2026-12-26T18:35:00Z',
        },
      },
    ]);

    render(
      <OperatorProvider>
        <CrossWebsiteView />
      </OperatorProvider>
    );

    expect(await screen.findByText('COMPLETED')).toBeInTheDocument();
    expect(screen.getByText('NOT FOUND')).toBeInTheDocument();
    expect(screen.getByText('BLOCKED')).toBeInTheDocument();
    expect(screen.getByText('Lowest Observed Price')).toBeInTheDocument();
    expect(
      screen.getByText(/Lowest observed price: ₹69,999 on flipkart\.com/i)
    ).toBeInTheDocument();
  });
});
