import { test, expect } from '@playwright/test';
import { getCorsHeaders, mockAuthenticatedUser } from './test-utils';

const SUPPORTED_PROVIDERS = {
  onnx: {
    name: 'Shipped ONNX (Local CPU)',
    default_base_url: null,
    requires_key: false,
    is_builtin: true,
    recommended_models: ['nomic-ai/nomic-embed-text-v1.5-Q', 'BAAI/bge-base-en-v1.5'],
    default_model: 'nomic-ai/nomic-embed-text-v1.5-Q',
  },
  openai: {
    name: 'OpenAI',
    default_base_url: 'https://api.openai.com/v1',
    requires_key: true,
    is_builtin: false,
    recommended_models: ['text-embedding-3-small', 'text-embedding-3-large'],
    default_model: 'text-embedding-3-small',
  },
  ollama: {
    name: 'Ollama (Local)',
    default_base_url: 'http://localhost:11434/v1',
    requires_key: false,
    is_builtin: false,
    recommended_models: ['nomic-embed-text', 'bge-base-en-v1.5'],
    default_model: 'nomic-embed-text',
  },
};

test.describe('Embedding Engine Settings', () => {
  test.beforeEach(async ({ page }) => {
    await mockAuthenticatedUser(page, 'admin');

    let currentConfig = {
      provider: 'onnx',
      model: 'nomic-ai/nomic-embed-text-v1.5-Q',
      base_url: null as string | null,
      has_api_key: false,
      masked_api_key: null as string | null,
      dimension: 768,
      is_default_builtin: true,
      supported_providers: SUPPORTED_PROVIDERS,
      configured_providers: {
        onnx: {
          provider: 'onnx',
          name: 'Shipped ONNX (Local CPU)',
          is_active: true,
          active_model: 'nomic-ai/nomic-embed-text-v1.5-Q',
          available_models: ['nomic-ai/nomic-embed-text-v1.5-Q', 'BAAI/bge-base-en-v1.5'],
          masked_key: null,
          has_saved_key: false,
          base_url: null,
          requires_key: false,
        },
      } as Record<string, unknown>,
    };

    await page.route(/.*\/api(\/v1)?\/system\/embeddings\/config/, async (route) => {
      if (route.request().method() === 'GET') {
        await route.fulfill({
          status: 200,
          headers: getCorsHeaders(route),
          contentType: 'application/json',
          body: JSON.stringify(currentConfig),
        });
        return;
      }

      if (route.request().method() === 'POST') {
        const body = route.request().postDataJSON() as {
          provider: string;
          model: string;
          api_key?: string | null;
          base_url?: string | null;
        };
        const isBuiltin = body.provider === 'onnx';
        const hasKey = !isBuiltin && Boolean(body.api_key);
        currentConfig = {
          ...currentConfig,
          provider: body.provider,
          model: body.model,
          base_url: isBuiltin ? null : (body.base_url || 'https://api.openai.com/v1'),
          has_api_key: hasKey,
          masked_api_key: hasKey ? 'sk-e...9999' : null,
          is_default_builtin: isBuiltin,
          configured_providers: {
            ...currentConfig.configured_providers,
            [body.provider]: {
              provider: body.provider,
              name: body.provider,
              is_active: true,
              active_model: body.model,
              available_models: [body.model],
              masked_key: hasKey ? 'sk-e...9999' : null,
              has_saved_key: hasKey,
              base_url: isBuiltin ? null : (body.base_url || 'https://api.openai.com/v1'),
              requires_key: body.provider === 'openai',
            },
          },
        };
        await route.fulfill({
          status: 200,
          headers: getCorsHeaders(route),
          contentType: 'application/json',
          body: JSON.stringify({ status: 'success', config: currentConfig }),
        });
      }
    });

    await page.route(/.*\/api(\/v1)?\/system\/embeddings\/test/, async (route) => {
      const body = route.request().postDataJSON() as { provider: string; model: string };
      await route.fulfill({
        status: 200,
        headers: getCorsHeaders(route),
        contentType: 'application/json',
        body: JSON.stringify({
          success: true,
          latency_ms: 42,
          dimensions: 768,
          provider: body.provider,
          model: body.model,
        }),
      });
    });
  });

  test('defaults to shipped ONNX and allows testing, saving OpenAI, and resetting to default', async ({ page }) => {
    await page.goto('/config?tab=embeddings');

    await expect(page.getByText('Semantic RAG & Taste Embedding Engine')).toBeVisible();
    await expect(page.getByText('DEFAULT — SHIPPED ONNX ACTIVE')).toBeVisible();
    await expect(page.getByText('IN-PROCESS CPU ONNX INFERENCE')).toBeVisible();

    // Select OpenAI provider card
    await page.getByRole('button', { name: /OpenAI/i }).first().click();

    const apiKeyInput = page.getByPlaceholder('Enter your provider API key (e.g. sk-...)');
    await expect(apiKeyInput).toBeVisible();
    await apiKeyInput.fill('sk-embed-test-key-9999');

    // Test connection
    await page.getByRole('button', { name: 'TEST CONNECTION' }).click();
    await expect(page.getByText(/Verified OPENAI \(text-embedding-3-small\) -> 768D vector/i)).toBeVisible();

    // Save & activate OpenAI
    await page.getByRole('button', { name: 'SAVE & ACTIVATE' }).click();
    await expect(page.getByText('KEY ACTIVE (sk-e...9999)')).toBeVisible();

    // Reset back to default ONNX
    const resetBtn = page.getByRole('button', { name: 'RESET TO DEFAULT (ONNX)' });
    await expect(resetBtn).toBeVisible();
    await resetBtn.click();
    await expect(page.getByText('DEFAULT — SHIPPED ONNX ACTIVE')).toBeVisible();
  });
});
