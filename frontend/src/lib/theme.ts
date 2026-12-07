import type { GlobalThemeOverrides } from 'naive-ui'

const common = {
  fontFamily: 'Inter, "Segoe UI Variable", "Segoe UI", Roboto, system-ui, -apple-system, sans-serif',
  fontFamilyMono: '"JetBrains Mono", "Cascadia Code", Consolas, ui-monospace, monospace',
  primaryColor: '#5b7cfa', primaryColorHover: '#7591ff', primaryColorPressed: '#4a68e0', primaryColorSuppl: '#5b7cfa',
  borderRadius: '8px', borderRadiusSmall: '6px',
}

export const darkOverrides: GlobalThemeOverrides = {
  common: { ...common, bodyColor: '#0f1115', cardColor: '#161920', modalColor: '#1a1d25', popoverColor: '#1d2029', tableColor: '#161920', borderColor: '#272b35', dividerColor: '#242832' },
  Card: { borderColor: '#242832', titleFontSizeSmall: '15px', titleFontSizeMedium: '15px' },
  Layout: { siderColor: '#12141a', headerColor: 'rgba(15,17,21,.86)', color: '#0f1115' },
  Menu: { itemHeight: '40px' },
  DataTable: { thColor: '#1a1d25', tdColor: '#161920', tdColorHover: '#1c2029', borderColor: '#242832' },
}

export const lightOverrides: GlobalThemeOverrides = {
  common: { ...common, bodyColor: '#f5f6fa', cardColor: '#ffffff', borderColor: '#e3e5ec' },
  Card: { borderColor: '#e6e8ef', titleFontSizeSmall: '15px', titleFontSizeMedium: '15px' },
  Layout: { siderColor: '#ffffff', headerColor: 'rgba(245,246,250,.86)', color: '#f5f6fa' },
  Menu: { itemHeight: '40px' },
  DataTable: { thColor: '#f7f8fb' },
}

/** Series palette shared by all charts (good contrast in both themes). */
export const PALETTE = ['#5b7cfa', '#36c5a0', '#f5a524', '#e5596b', '#a77bf3', '#3fb6e8', '#8bc34a', '#ff8a5c', '#d264b6', '#7a8599', '#c9b037', '#4dd0e1']
