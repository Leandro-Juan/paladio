import { test, expect } from '@playwright/experimental-ct-react';
import { CostsSummaryCards } from '../../src/components/trip-workspace/costs/CostsSummaryCards';
import { DisplayExpenseItem } from '../../src/components/trip-workspace/costs/ExpenseRow';

test.describe('CostsSummaryCards Component - Expenses By Day Graph', () => {
  test('renders daily spending pace and expenses by day graph below total spend', async ({ mount, page }) => {
    const mockExpenses: DisplayExpenseItem[] = [
      {
        id: 'exp-1',
        source: 'logged',
        title: 'Sushi Dinner',
        category: 'food',
        amount: 80,
        convertedAmount: 80,
        currency: 'EUR',
        date: '2026-10-21',
        payerId: 'user-1',
        payerName: 'Alex',
      },
      {
        id: 'exp-2',
        source: 'logged',
        title: 'Metro Tickets',
        category: 'transit',
        amount: 25.82,
        convertedAmount: 25.82,
        currency: 'EUR',
        date: '2026-10-22',
        payerId: 'user-1',
        payerName: 'Alex',
      },
      {
        id: 'exp-3',
        source: 'logged',
        title: 'Museum Entry',
        category: 'activities',
        amount: 100,
        convertedAmount: 100,
        currency: 'EUR',
        date: '2026-10-23',
        payerId: 'user-1',
        payerName: 'Alex',
      },
    ];

    const mockTotals = {
      owe: 0,
      owed: 0,
      totalSpend: 205.82,
      myShare: 205.82,
      myPaid: 205.82,
      currency: 'EUR',
    };

    await mount(
      <CostsSummaryCards
        totals={mockTotals}
        activeCurrency="EUR"
        destinationCurrency="EUR"
        destinationCity="Tokyo"
        startDate="2026-10-21"
        endDate="2026-10-25"
        todaySpend={0}
        totalBudget={1339.9}
        expenses={mockExpenses}
      />
    );

    // The converter is the default card, also when both currencies match.
    const fx = page.getByTestId('costs-currency-converter-card');
    await expect(fx).toContainText('1 EUR = 1.0000 EUR');
    await expect(fx).not.toContainText('Live rate');

    // Spending pace stays one click away.
    await page.getByRole('button', { name: 'Pace' }).click();

    // Verify main card header
    await expect(page.getByText('Daily Spending Pace & Runway')).toBeVisible();

    // Verify old 2-column widgets have been removed
    await expect(page.getByText("TODAY'S SPENDING PACE")).not.toBeVisible();
    await expect(page.getByText("REMAINING TRIP RUNWAY")).not.toBeVisible();

    // Verify Expenses By Day graph header
    await expect(page.getByText('EXPENSES BY DAY')).toBeVisible();

    // Verify Day labels for the 5-day horizon
    await expect(page.getByText('Day 1')).toBeVisible();
    await expect(page.getByText('Day 2')).toBeVisible();
    await expect(page.getByText('Day 3')).toBeVisible();
    await expect(page.getByText('Day 4')).toBeVisible();
    await expect(page.getByText('Day 5')).toBeVisible();

    // Hover Day 1 and verify tooltip / inspector updates
    await page.getByText('Day 1').hover();
    await expect(page.getByText(/item/i).first()).toBeVisible();

    // Verify blue Total Trip Spend card displays / total budget
    await expect(page.getByText('Total trip spend')).toBeVisible();
    await expect(page.getByText(/\/.*1[.,]?339/i)).toBeVisible();
  });

  test('formats small rates without rounding them to zero or calling them live', async ({ mount, page }) => {
    await mount(
      <CostsSummaryCards
        totals={{ owe: 0, owed: 0, totalSpend: 0, myShare: 0, myPaid: 0, currency: 'EUR' }}
        activeCurrency="EUR"
        destinationCurrency="VND"
        exchangeRate={0.0000356}
        isLiveRate={false}
      />
    );

    const fx = page.getByTestId('costs-currency-converter-card');
    await expect(fx).toContainText('1 VND = 0.0000356 EUR');
    await expect(fx).toContainText('1 EUR = 28089.8876 VND');
    await expect(fx).not.toContainText('Live rate');
    await expect(fx.getByText('LIVE ECB')).toHaveCount(0);
  });

  test('renders euro symbol after the number and pads decimal fractions', async ({ mount, page }) => {
    await mount(
      <CostsSummaryCards
        totals={{
          owe: 0,
          owed: 1133.4,
          totalSpend: 6324.4,
          myShare: 854.6,
          myPaid: 1988,
          ticketSpend: 2930,
          currency: 'EUR',
        }}
        activeCurrency="EUR"
        destinationCurrency="EUR"
        totalBudget={3163.3}
      />
    );

    const renderedText = await page.locator('body').innerText();
    const rawText = (await page.locator('body').textContent()) ?? '';
    expect(renderedText).not.toMatch(/\d\s*€\.\d/);
    expect(renderedText).not.toMatch(/€[ \t]*\d/);
    expect(rawText).toContain('1,133.40€');
    expect(rawText).toContain('6,324.40€');
    expect(rawText).toContain('/ 3,163.30€');
    expect(rawText).toContain('854.60€');
    expect(rawText).toContain('1,988€');
    expect(rawText).toContain('2,930€');
  });

  test('keeps prefix symbol for non-EUR currencies', async ({ mount, page }) => {
    await mount(
      <CostsSummaryCards
        totals={{
          owe: 0,
          owed: 1133.4,
          totalSpend: 1133.4,
          myShare: 1133.4,
          myPaid: 1133.4,
          currency: 'USD',
        }}
        activeCurrency="USD"
        destinationCurrency="USD"
      />
    );

    const bodyText = (await page.locator('body').textContent()) ?? '';
    expect(bodyText).toContain('$1,133.40');
  });
});
