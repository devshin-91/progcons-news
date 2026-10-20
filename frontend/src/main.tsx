import { createRoot } from 'react-dom/client';
import App from './App';
import { initVitals, startAction } from './metrics';
import './style.css';
initVitals(); startAction('initial_load');
createRoot(document.getElementById('root')!).render(<App />);
