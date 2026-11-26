import { act, cleanup, renderHook } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { useStationScaleStatus } from './useStationScaleStatus';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('comparte la consulta en curso con la captura y suspende el sondeo cuando se oculta el puesto', async () => {
  vi.useFakeTimers();
  const visibility = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false);
  let finish;
  const fetcher = vi.fn(() => new Promise(resolve => { finish = resolve; }));
  vi.stubGlobal('fetch', fetcher);
  const { result, unmount } = renderHook(() => useStationScaleStatus());
  const pending = result.current.refreshScaleStatus();
  expect(fetcher).toHaveBeenCalledTimes(1);
  await act(async () => {
    finish({ ok:true, json:async () => ({ modo:'accura', disponible:true, kg_en_vivo:'4.900', base:'NT' }) });
    await pending;
  });
  expect(result.current.scaleStatus.kg_en_vivo).toBe('4.900');
  visibility.mockReturnValue(true);
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  await vi.advanceTimersByTimeAsync(3000);
  expect(fetcher).toHaveBeenCalledTimes(1);
  visibility.mockReturnValue(false);
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(fetcher).toHaveBeenCalledTimes(2);
  const signal = fetcher.mock.calls[1][1].signal;
  unmount();
  expect(signal.aborted).toBe(true);
});
