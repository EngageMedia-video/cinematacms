import useUiLayoutStore from '../../../../shared/stores/uiLayoutStore.js';

export function useThemeSwitcher() {
	const mode = useUiLayoutStore((state) => state.themeMode);
	const toggleThemeMode = useUiLayoutStore((state) => state.toggleThemeMode);

	function toggleMode() {
		toggleThemeMode();
		window.CinemataAnalytics?.track('theme_change');
	}

	return [mode, toggleMode];
}
