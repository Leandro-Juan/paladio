import { test, expect } from '@playwright/experimental-ct-react';
import type { Page } from '@playwright/test';
import { LocationToggleHarness } from './LocationToggleHarness';
import { getDeviceNearbyCircleParam } from '@/utils/deviceLocation';

interface GeoMock {
  watchCalls: PositionOptions[];
  clearCalls: number[];
  emit: (coords: { latitude: number; longitude: number; accuracy: number }) => void;
  fail: (code: number) => void;
}

declare global {
  interface Window {
    __geo: GeoMock;
  }
}

async function mockGeolocation(page: Page) {
  await page.evaluate(() => {
    const mock: GeoMock = {
      watchCalls: [],
      clearCalls: [],
      emit: () => {},
      fail: () => {},
    };
    Object.defineProperty(navigator, 'geolocation', {
      configurable: true,
      value: {
        watchPosition: (
          success: PositionCallback,
          error: PositionErrorCallback,
          options?: PositionOptions
        ) => {
          mock.watchCalls.push(options ?? {});
          mock.fail = (code) => {
            error({
              code,
              message: 'denied',
              PERMISSION_DENIED: 1,
              POSITION_UNAVAILABLE: 2,
              TIMEOUT: 3,
            });
          };
          mock.emit = ({ latitude, longitude, accuracy }) => {
            success({
              coords: {
                latitude,
                longitude,
                accuracy,
                altitude: null,
                altitudeAccuracy: null,
                heading: null,
                speed: null,
                toJSON: () => ({}),
              },
              timestamp: Date.now(),
              toJSON: () => ({}),
            });
          };
          return 7;
        },
        clearWatch: (id: number) => {
          mock.clearCalls.push(id);
        },
        getCurrentPosition: () => {},
      },
    });
    window.__geo = mock;
  });
}

test.beforeEach(async ({ page }) => {
  await page.evaluate(() => localStorage.clear());
  await mockGeolocation(page);
});

test('off by default, then on sends coordinates and off clears the watch', async ({ mount, page }) => {
  const component = await mount(<LocationToggleHarness />);

  const offBtn = component.getByRole('button', { name: 'Activate location' });
  await expect(offBtn).toHaveAttribute('aria-pressed', 'false');
  await expect(offBtn).toHaveAttribute('data-tooltip', 'Activate location');
  await expect(offBtn).toHaveText('');
  const box = await offBtn.boundingBox();
  expect(box).not.toBeNull();
  expect(Math.round(box!.width)).toBe(32);
  expect(Math.round(box!.height)).toBe(32);
  const borderRadius = await offBtn.evaluate((el) => parseFloat(getComputedStyle(el).borderRadius));
  expect(borderRadius).toBeGreaterThanOrEqual(16);

  await expect(component.getByTestId('probe')).toHaveText('off:no-position');
  expect(await page.evaluate(() => window.__geo.watchCalls.length)).toBe(0);

  await offBtn.click();

  const onBtn = component.getByRole('button', { name: 'Deactivate location' });
  await expect(onBtn).toHaveAttribute('aria-pressed', 'true');
  await expect(onBtn).toHaveAttribute('data-tooltip', 'Deactivate location');
  const activeColors = await onBtn.evaluate((el) => {
    const btnBg = getComputedStyle(el).backgroundColor;
    const probe = document.createElement('div');
    probe.style.backgroundColor = 'var(--color-accent-primary)';
    document.body.appendChild(probe);
    const accentBg = getComputedStyle(probe).backgroundColor;
    probe.remove();
    return { btnBg, accentBg };
  });
  expect(activeColors.btnBg).toBe(activeColors.accentBg);
  expect(activeColors.btnBg).not.toBe('rgb(37, 99, 235)');

  await expect.poll(() => page.evaluate(() => window.__geo.watchCalls.length)).toBe(1);
  expect(
    await page.evaluate(() => window.__geo.watchCalls[0].enableHighAccuracy)
  ).toBe(true);

  await page.evaluate(() =>
    window.__geo.emit({ latitude: 35.68, longitude: 139.76, accuracy: 10 })
  );
  await expect(component.getByTestId('probe')).toHaveText('on:35.68,139.76');

  await onBtn.click();

  await expect(component.getByTestId('probe')).toHaveText('off:no-position');
  expect(await page.evaluate(() => window.__geo.clearCalls)).toEqual([7]);
  expect(
    await page.evaluate(() => localStorage.getItem('paladio-location-enabled'))
  ).toBe('0');
});

test('restores stored ON after remount without a tap and starts watching', async ({ mount, page }) => {
  await page.evaluate(() => {
    localStorage.setItem('paladio-location-enabled', '1');
    localStorage.setItem('paladio-location-notice-seen', '1');
  });

  const component = await mount(<LocationToggleHarness />);

  await expect(component.getByRole('button', { name: 'Deactivate location' })).toHaveAttribute(
    'aria-pressed',
    'true'
  );
  await expect.poll(() => page.evaluate(() => window.__geo.watchCalls.length)).toBe(1);
  expect(
    await page.evaluate(() => window.__geo.watchCalls[0].enableHighAccuracy)
  ).toBe(true);
});

test('stored ON watches only on trip workspace routes and clears the fix when leaving', async ({ mount, page }) => {
  await page.evaluate(() => {
    localStorage.setItem('paladio-location-enabled', '1');
    localStorage.setItem('paladio-location-notice-seen', '1');
  });

  const component = await mount(<LocationToggleHarness pathname="/vault/mock-trip-123" />);
  await expect(component.getByRole('button', { name: 'Deactivate location' })).toHaveAttribute(
    'aria-pressed',
    'true'
  );
  expect(await page.evaluate(() => window.__geo.watchCalls.length)).toBe(0);

  await component.update(<LocationToggleHarness pathname="/trips/mock-trip-123" />);
  await expect.poll(() => page.evaluate(() => window.__geo.watchCalls.length)).toBe(1);
  await page.evaluate(() =>
    window.__geo.emit({ latitude: 35.68, longitude: 139.76, accuracy: 10 })
  );
  await expect(component.getByTestId('probe')).toHaveText('on:35.68,139.76');

  await component.update(<LocationToggleHarness pathname="/vault/mock-trip-123" />);
  await expect(component.getByTestId('probe')).toHaveText('on:no-position');
  expect(await page.evaluate(() => window.__geo.clearCalls)).toEqual([7]);

  await component.update(<LocationToggleHarness pathname="/dashboard" />);
  expect(await page.evaluate(() => window.__geo.watchCalls.length)).toBe(1);

  await component.update(<LocationToggleHarness pathname="/trips/mock-trip-123" />);
  await expect.poll(() => page.evaluate(() => window.__geo.watchCalls.length)).toBe(2);
});

test('first-enable provider notice is not shown again after remount', async ({ mount, page }) => {
  const first = await mount(<LocationToggleHarness />);
  await first.getByRole('button', { name: 'Activate location' }).click();
  await expect(first.getByRole('button', { name: 'Deactivate location' })).toBeVisible();
  expect(
    await page.evaluate(() => localStorage.getItem('paladio-location-notice-seen'))
  ).toBe('1');
  const noticeCount = await page.evaluate(
    () => JSON.parse(localStorage.getItem('paladio_notifications_guest') || '[]').length
  );
  expect(noticeCount).toBe(1);

  await first.unmount();
  const second = await mount(<LocationToggleHarness />);
  await expect(second.getByRole('button', { name: 'Deactivate location' })).toBeVisible();
  expect(
    await page.evaluate(
      () => JSON.parse(localStorage.getItem('paladio_notifications_guest') || '[]').length
    )
  ).toBe(1);
});

test('revoked permission on resume flips off, stores off, and stops watching', async ({ mount, page }) => {
  await page.evaluate(() => {
    localStorage.setItem('paladio-location-enabled', '1');
    localStorage.setItem('paladio-location-notice-seen', '1');
  });

  const component = await mount(<LocationToggleHarness />);
  await expect(component.getByRole('button', { name: 'Deactivate location' })).toBeVisible();
  await expect.poll(() => page.evaluate(() => window.__geo.watchCalls.length)).toBe(1);

  await page.evaluate(() => window.__geo.fail(1));

  await expect(component.getByRole('button', { name: 'Activate location' })).toHaveAttribute(
    'aria-pressed',
    'false'
  );
  await expect(component.getByTestId('probe')).toHaveText('off:no-position');
  expect(
    await page.evaluate(() => localStorage.getItem('paladio-location-enabled'))
  ).toBe('0');
  expect(await page.evaluate(() => window.__geo.clearCalls)).toEqual([7]);
});

test('a fix moving less than 50 m keeps the current position', async ({ mount, page }) => {
  await page.evaluate(() => localStorage.setItem('paladio-location-enabled', '1'));
  const component = await mount(<LocationToggleHarness />);
  await expect(component.getByRole('button', { name: 'Deactivate location' })).toBeVisible();

  await page.evaluate(() =>
    window.__geo.emit({ latitude: 35.68, longitude: 139.76, accuracy: 10 })
  );
  await expect(component.getByTestId('probe')).toHaveText('on:35.68,139.76');

  await page.evaluate(() =>
    window.__geo.emit({ latitude: 35.68027, longitude: 139.76, accuracy: 10 })
  );
  await expect(component.getByTestId('probe')).toHaveText('on:35.68,139.76');

  await page.evaluate(() =>
    window.__geo.emit({ latitude: 35.68054, longitude: 139.76, accuracy: 10 })
  );
  await expect(component.getByTestId('probe')).toHaveText('on:35.68054,139.76');
});

test('POSITION_UNAVAILABLE keeps the toggle on and does not store OFF', async ({ mount, page }) => {
  await page.evaluate(() => localStorage.setItem('paladio-location-enabled', '1'));
  const component = await mount(<LocationToggleHarness />);
  await expect(component.getByRole('button', { name: 'Deactivate location' })).toBeVisible();

  await page.evaluate(() => window.__geo.fail(2));

  await expect(component.getByRole('button', { name: 'Deactivate location' })).toHaveAttribute(
    'aria-pressed',
    'true'
  );
  expect(
    await page.evaluate(() => localStorage.getItem('paladio-location-enabled'))
  ).toBe('1');
  expect(await page.evaluate(() => window.__geo.clearCalls)).toEqual([]);
});

test('far device position adds no nearby search circle params', () => {
  const tripPoint = { lat: 35.68, lng: 139.76 };

  expect(
    getDeviceNearbyCircleParam({ lat: 48.8566, lng: 2.3522 }, true, false, '', [tripPoint])
  ).toBe('');
  expect(
    getDeviceNearbyCircleParam(tripPoint, true, false, '', [tripPoint])
  ).toContain('circle_lat=35.68');
});
