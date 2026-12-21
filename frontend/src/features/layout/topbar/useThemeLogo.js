import useUiLayoutStore from '../../shared/stores/uiLayoutStore.js';

export function useThemeLogo(variant = 'desktop') {
	return useUiLayoutStore((state) => (variant === 'mobile' ? state.logoMobile : state.logoDesktop));
}
