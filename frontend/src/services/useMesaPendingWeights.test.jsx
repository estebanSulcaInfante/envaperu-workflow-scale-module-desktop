import { act, cleanup, renderHook } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { useMesaPendingWeights } from './useMesaPendingWeights';

beforeEach(() => vi.useFakeTimers());
afterEach(() => { cleanup(); vi.useRealTimers(); vi.restoreAllMocks(); });

function mount(read, enabled = true) {
  return renderHook(() => {
    const [state, setState] = useState({ pendientes: [], sesiones: ['vigente'] });
    useMesaPendingWeights(enabled, state.pendientes, setState, read);
    return { state, setState };
  });
}

it('actualiza solo los pendientes con la vista visible y evita otra petición simultánea', async () => {
  let hidden = true;
  vi.spyOn(document, 'hidden', 'get').mockImplementation(() => hidden);
  let resolveRead;
  const read = vi.fn(() => new Promise(resolve => { resolveRead = resolve; }));
  const hook = mount(read);
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(read).not.toHaveBeenCalled();
  hidden = false;
  await act(async () => {
    document.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
    await vi.advanceTimersByTimeAsync(30_000);
  });
  expect(read).toHaveBeenCalledTimes(1);
  expect(read.mock.calls[0][0]).toBe('/estado?vista=pendientes');
  await act(async () => { resolveRead({ pendientes: [{codigo:'INV-1'}] }); });
  expect(hook.result.current.state).toEqual({ pendientes:[{codigo:'INV-1'}], sesiones:['vigente'] });
});

it('conserva el resultado más reciente de una operación de mesa aunque una consulta anterior termine después', async () => {
  let resolveRead;
  const read = vi.fn(() => new Promise(resolve => { resolveRead = resolve; }));
  const hook = mount(read);
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  const signal = read.mock.calls[0][1].signal;
  act(() => hook.result.current.setState(s => ({ ...s, pendientes:[{codigo:'NUEVA'}] })));
  await act(async () => { resolveRead({pendientes:[]}); });
  expect(signal.aborted).toBe(true);
  expect(hook.result.current.state.pendientes).toEqual([{codigo:'NUEVA'}]);
});
