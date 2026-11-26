import { useCallback, useEffect, useRef, useState } from 'react';
import { EMPTY_SCALE, getMesaScaleStatus, scaleErrorMessage } from './mesaScale';

const SAMPLE_INTERVAL = 300;
const RETRY_INTERVAL = 1500;
const INITIAL = { status: EMPTY_SCALE, warning: '', connection: 'unknown' };

export function useStationScaleStatus(enabled = true) {
  const [reading, setReading] = useState(INITIAL);
  const inFlight = useRef(null);

  const refreshScaleStatus = useCallback(() => {
    if (inFlight.current) return inFlight.current.promise;
    const controller = new AbortController();
    const publish = (status, warning, connection) => {
      if (controller.signal.aborted) return;
      setReading(previous => {
        const unchanged = previous.warning === warning && previous.connection === connection
          && Object.keys(status).every(key => status[key] === previous.status[key]);
        return unchanged ? previous : { status, warning, connection };
      });
    };
    const promise = getMesaScaleStatus(globalThis.fetch, { signal: controller.signal })
      .then(status => {
        const connection = status.modo === 'manual' ? 'manual' :
          status.modo === 'accura' && status.disponible ? 'connected' : 'disconnected';
        publish(status, status.modo ? '' : 'No se pudo identificar el modo de la balanza.', connection);
        return status;
      })
      .catch(error => {
        publish(EMPTY_SCALE, scaleErrorMessage(error, 'No se pudo consultar la balanza.'), 'disconnected');
        throw error;
      })
      .finally(() => {
        if (inFlight.current?.controller === controller) inFlight.current = null;
      });
    inFlight.current = { controller, promise };
    return promise;
  }, []);

  useEffect(() => {
    if (!enabled) return;
    let active = true;
    let sampling = false;
    let timer;
    async function sample() {
      if (!active || sampling || document.hidden) return;
      sampling = true;
      let delay = RETRY_INTERVAL;
      try {
        const status = await refreshScaleStatus();
        if (status.modo === 'accura' && status.disponible) delay = SAMPLE_INTERVAL;
      } catch {
        // El aviso permanece visible mientras se reintenta la conexión.
      } finally {
        sampling = false;
        if (active && !document.hidden) timer = window.setTimeout(sample, delay);
      }
    }
    function visibilityChanged() {
      window.clearTimeout(timer);
      if (!document.hidden) sample();
    }
    document.addEventListener('visibilitychange', visibilityChanged);
    sample();
    return () => {
      active = false;
      window.clearTimeout(timer);
      document.removeEventListener('visibilitychange', visibilityChanged);
      inFlight.current?.controller.abort();
      inFlight.current = null;
    };
  }, [enabled, refreshScaleStatus]);

  return {
    scaleStatus: reading.status,
    scaleStatusWarning: reading.warning,
    scaleConnection: reading.connection,
    refreshScaleStatus,
  };
}
