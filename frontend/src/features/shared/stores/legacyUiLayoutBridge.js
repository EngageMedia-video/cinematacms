// The one modern module that reads the legacy Flux LayoutStore and ThemeStore.
// They stay the only writers of sidebar visibility and theme mode while legacy
// pages still use them: they own the body classes, the BrowserCache entry and
// the legacy listeners. uiLayoutStore.js mirrors what they hold.
import * as LayoutActions from '../../../static/js/actions/LayoutActions.js';
import * as ThemeActions from '../../../static/js/actions/ThemeActions.js';
import LayoutStore from '../../../static/js/stores/LayoutStore.js';
import ThemeStore from '../../../static/js/stores/ThemeStore.js';

export function readLegacyUiLayout() {
	return {
		sidebarVisible: Boolean(LayoutStore.get('visible-sidebar')),
		themeMode: ThemeStore.get('mode'),
		logoDesktop: ThemeStore.get('logo'),
		logoMobile: ThemeStore.get('logo-mobile'),
	};
}

export function subscribeLegacyUiLayout(onChange) {
	LayoutStore.on('sidebar-visibility-change', onChange);
	ThemeStore.on('mode-change', onChange);
	return () => {
		LayoutStore.removeListener('sidebar-visibility-change', onChange);
		ThemeStore.removeListener('mode-change', onChange);
	};
}

export const toggleLegacySidebar = LayoutActions.toggleSidebar;
export const toggleLegacyThemeMode = ThemeActions.toggleMode;
