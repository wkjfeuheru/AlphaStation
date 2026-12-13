import { ConfigProvider } from 'antd'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { createRoot } from 'react-dom/client'
import { App } from './App'
import './styles/tokens.css'
import './styles/styles.css'
import './styles/system.css'
import './styles/workbench.css'
import './styles/home.css'
import './styles/research.css'

createRoot(document.getElementById('root')!).render(
  <ConfigProvider theme={{ token: { colorPrimary: getComputedStyle(document.documentElement).getPropertyValue('--accent').trim() } }}>
    <QueryClientProvider client={new QueryClient()}>
      <App />
    </QueryClientProvider>
  </ConfigProvider>,
)
