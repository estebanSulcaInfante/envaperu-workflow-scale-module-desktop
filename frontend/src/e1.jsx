import React from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import MesaInventory from './components/MesaInventory';

export function E1Inventory() {
  return <MesaInventory initialView="mesa" stationName="Balanza de producción · PESAJE-PLANTA-01" />;
}

if (document.getElementById('root')) {
  createRoot(document.getElementById('root')).render(
    <React.StrictMode>
      <E1Inventory />
    </React.StrictMode>,
  );
}
