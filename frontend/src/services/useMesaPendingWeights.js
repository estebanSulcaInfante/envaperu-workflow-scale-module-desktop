import { useEffect } from 'react';

const REFRESH_MS = 30_000;

export function useMesaPendingWeights(enabled, pendingAtStart, setState, read) {
  useEffect(() => {
    if (!enabled) return;
    let lastRead = Date.now();
    let request;
    let active = true;

    const refresh = async () => {
      if (document.hidden || request || Date.now() - lastRead < REFRESH_MS) return;
      lastRead = Date.now();
      request = new AbortController();
      const timeout = window.setTimeout(() => request?.abort(), 15_000);
      try {
        const data = await read('/estado?vista=pendientes', {signal:request.signal, cache:'no-store'});
        if (!active || !Array.isArray(data.pendientes)) return;
        setState(current => {
          if (current.pendientes !== pendingAtStart) return current;
          if (!current.pendientes.length && !data.pendientes.length) return current;
          return { ...current, pendientes: data.pendientes };
        });
      } catch {
        // Conservar la última cola conocida hasta recuperar la conexión.
      } finally {
        window.clearTimeout(timeout);
        request = undefined;
      }
    };

    const timer = window.setInterval(refresh, REFRESH_MS);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('focus', refresh);
    return () => {
      active = false;
      request?.abort();
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('focus', refresh);
    };
  }, [enabled, pendingAtStart, setState, read]);
}
