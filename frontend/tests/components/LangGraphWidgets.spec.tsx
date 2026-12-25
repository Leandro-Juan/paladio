import { test, expect } from '@playwright/experimental-ct-react';
import { DeepPlanToggle } from '@/components/trip-creation/DeepPlanToggle';
import { GuardianAlertBanner } from '@/components/trip-workspace/GuardianAlertBanner';
import { BatchReconcileDiff } from '@/components/trip-creation/BatchReconcileDiff';
import { AgentMessageList } from '@/components/trip-agent/AgentMessageList';

test.describe('LangGraph opt-in widgets', () => {
  test('DeepPlanToggle disables AI mode when LLM is unavailable and toggles when available', async ({ mount }) => {
    const changes: boolean[] = [];
    const unavailable = await mount(
      <DeepPlanToggle value={false} onChange={(v) => changes.push(v)} llmAvailable={false} />
    );
    await expect(unavailable.getByRole('button', { name: 'AI Deep Plan' })).toBeDisabled();
    await unavailable.unmount();

    const available = await mount(
      <DeepPlanToggle value={false} onChange={(v) => changes.push(v)} llmAvailable={true} providerLabel="openai" />
    );
    const aiBtn = available.getByRole('button', { name: 'AI Deep Plan' });
    await expect(aiBtn).toBeEnabled();
    await aiBtn.click();
    expect(changes).toEqual([true]);
  });

  test('GuardianAlertBanner renders deltas and handles apply/dismiss', async ({ mount }) => {
    const events: Array<{ id: string; action: string; optionId?: string }> = [];
    const component = await mount(
      <GuardianAlertBanner
        run={{
          id: 'g_1',
          interrupt_payload: {
            headline: 'Rain forecast on Day 2',
            options: [
              {
                option_id: 'opt_indoor',
                strategy: 'indoor_swap',
                title: 'Indoor swap',
                walking_delta_mins: -12,
                budget_delta: 0,
              },
            ],
          },
        }}
        onResolve={async (id, action, optionId) => {
          events.push({ id, action, optionId });
        }}
      />
    );
    await expect(component.getByText('Rain forecast on Day 2')).toBeVisible();
    await expect(component.getByText('Walk: -12m')).toBeVisible();
    await component.getByRole('button', { name: 'Apply Option' }).click();
    await component.getByRole('button', { name: 'Dismiss' }).click();
    expect(events).toEqual([
      { id: 'g_1', action: 'apply', optionId: 'opt_indoor' },
      { id: 'g_1', action: 'dismiss', optionId: undefined },
    ]);
  });

  test('BatchReconcileDiff pre-checks non-duplicates and submits selected IDs', async ({ mount }) => {
    let confirmed: string[] = [];
    let dismissed = false;
    const component = await mount(
      <BatchReconcileDiff
        diff={{
          conflicts: [{ type: 'DUPLICATE_IN_BATCH', message: 'PNR ABC123 appears twice.' }],
          proposed_tickets: [
            { item_id: 't1', title: 'Flight MAD -> NRT', ticket_type: 'flight', confirmation_code: 'ABC123' },
            { item_id: 't2', title: 'Duplicate Flight', ticket_type: 'flight', confirmation_code: 'ABC123', duplicate: true },
          ],
          proposed_expenses: [
            { item_id: 'e1', description: 'Ramen', amount: 18, currency: 'EUR' },
          ],
        }}
        onConfirm={async (ids) => {
          confirmed = ids;
        }}
        onDismiss={async () => {
          dismissed = true;
        }}
      />
    );
    await expect(component.getByRole('alert')).toContainText('PNR ABC123 appears twice.');
    await component.getByRole('button', { name: 'Confirm & Import (2)' }).click();
    expect(confirmed.sort()).toEqual(['e1', 't1']);
    await component.getByRole('button', { name: 'Dismiss' }).click();
    expect(dismissed).toBe(true);
  });

  test('AgentMessageList renders headings, bold labels, and inline code without stray markdown tokens', async ({ mount }) => {
    const content = [
      '### Day 1 Schedule Overview',
      '- **Morning:**',
      '- **Only YOU Boutique Hotel** (`` `09:00` `` - `` `10:00` ``)',
      '- **Flight Arrival Collision:** Day 1 starts at `09:00`.',
    ].join('\n');

    const component = await mount(
      <AgentMessageList
        messages={[
          {
            id: 'msg_md_1',
            role: 'assistant',
            content,
            timestamp: 1700000000000,
          },
        ]}
        onApproveProposal={() => {}}
        onRejectProposal={() => {}}
      />
    );

    await expect(component.getByText('Day 1 Schedule Overview')).toBeVisible();
    await expect(component.getByText('Morning:')).toBeVisible();
    await expect(component.getByText('09:00').first()).toBeVisible();
    const fullText = await component.innerText();
    expect(fullText).not.toContain('###');
    expect(fullText).not.toContain('*Morning:');
    expect(fullText).not.toContain('`');
  });
});
