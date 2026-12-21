import useUiLayoutStore from '../../shared/stores/uiLayoutStore.js';

export function useSidebarVisible() {
	return useUiLayoutStore((state) => state.sidebarVisible);
}
