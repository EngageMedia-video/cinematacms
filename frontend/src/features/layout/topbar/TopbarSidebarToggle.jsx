import { Icon } from '../../shared/components/Icon';
import useUiLayoutStore from '../../shared/stores/uiLayoutStore.js';
import { useSidebarVisible } from './useSidebarVisible';

export function TopbarSidebarToggle() {
	const isVisible = useSidebarVisible();
	const toggleSidebar = useUiLayoutStore((state) => state.toggleSidebar);

	return (
		<button
			type="button"
			onClick={toggleSidebar}
			aria-label={isVisible ? 'Close menu' : 'Open menu'}
			aria-expanded={isVisible}
			className="inline-flex items-center justify-center w-10 h-10 rounded-full bg-transparent text-text-on-chrome-strong hover:bg-bg-chrome transition-colors shrink-0 cursor-pointer"
		>
			<Icon name={isVisible ? 'close' : 'menu'} size={22} decorative />
		</button>
	);
}
