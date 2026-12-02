import { test, expect } from '@playwright/experimental-ct-react';
import { AgentComposer } from '@/components/trip-agent/AgentComposer';

test.describe('AgentComposer textarea', () => {
  test('hides the scrollbar until the content exceeds the max height', async ({ mount }) => {
    const component = await mount(
      <div style={{ width: 360 }}>
        <AgentComposer onSendMessage={() => {}} onCancel={() => {}} isWorking={false} />
      </div>
    );
    const textarea = component.getByRole('textbox');

    const readMetrics = () =>
      textarea.evaluate((el: HTMLTextAreaElement) => {
        el.scrollTop = el.scrollHeight;
        const maxScrollTop = el.scrollTop;
        el.scrollTop = 0;
        return {
          clientHeight: el.clientHeight,
          scrollHeight: el.scrollHeight,
          height: el.offsetHeight,
          overflowY: getComputedStyle(el).overflowY,
          maxScrollTop,
        };
      });

    await expect.poll(async () => (await readMetrics()).overflowY).toBe('hidden');
    let metrics = await readMetrics();
    expect(metrics.scrollHeight).toBeLessThanOrEqual(metrics.clientHeight);
    expect(metrics.maxScrollTop).toBe(0);

    await textarea.fill('Hello');
    await expect.poll(async () => (await readMetrics()).overflowY).toBe('hidden');
    metrics = await readMetrics();
    expect(metrics.scrollHeight).toBeLessThanOrEqual(metrics.clientHeight);
    expect(metrics.maxScrollTop).toBe(0);

    await textarea.fill(Array.from({ length: 10 }, (_, index) => `line ${index + 1}`).join('\n'));
    await expect.poll(async () => (await readMetrics()).height).toBe(120);
    metrics = await readMetrics();
    expect(metrics.scrollHeight).toBeGreaterThan(metrics.clientHeight);
    expect(metrics.maxScrollTop).toBeGreaterThan(0);
    expect(metrics.overflowY).toBe('auto');
  });
});
