import { create } from 'zustand';

import {
	readLegacyUiLayout,
	subscribeLegacyUiLayout,
	toggleLegacySidebar,
	toggleLegacyThemeMode,
} from './legacyUiLayoutBridge.js';

// Sidebar visibility, theme mode and the theme's logo URLs for modern components.
// The toggles go through the legacy stores, which write the value back here.
const useUiLayoutStore = create(() => ({
	...readLegacyUiLayout(),
	toggleSidebar: () => toggleLegacySidebar(),
	toggleThemeMode: () => toggleLegacyThemeMode(),
}));

subscribeLegacyUiLayout(() => useUiLayoutStore.setState(readLegacyUiLayout()));

export default useUiLayoutStore;
