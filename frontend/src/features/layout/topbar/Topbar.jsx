import React, { useContext, useEffect } from 'react';

import '../../../static/css/tailwind.css';

import UserContext from '../../../static/js/contexts/UserContext';
import { Icon } from '../../shared/components/Icon';
import { cn } from '../../shared/utils/classNames';
import { TopbarDonateButton } from './TopbarDonateButton';
import { TopbarIconButton } from './TopbarIconButton';
import { TopbarLogo } from './TopbarLogo';
import { TopbarMobileBar } from './TopbarMobileBar';
import { TopbarNotificationButton } from './TopbarNotificationButton';
import { TopbarSearchDesktop } from './TopbarSearchDesktop';
import { TopbarSearchMobileOverlay } from './TopbarSearchMobileOverlay';
import { TopbarSidebarToggle } from './TopbarSidebarToggle';
import { TopbarUploadButton } from './TopbarUploadButton';
import { TopbarUserMenu } from './TopbarUserMenu';
import useTopbarStore from './useTopbarStore';
import { useIsHomeRoute } from './useIsHomeRoute';
import { useSidebarVisible } from './useSidebarVisible';

export function Topbar() {
	const openMobileSearch = useTopbarStore((state) => state.openMobileSearch);
	const user = useContext(UserContext);
	const isHome = useIsHomeRoute();
	const sidebarVisible = useSidebarVisible();
	const isAnonymous = Boolean(user?.is?.anonymous);
	// Anonymous users get a full-width search bar in row 2 whenever row 2 has
	// no UPLOAD action to show (home, or sidebar drawer open). In those cases
	// the top-row search icon would be redundant.
	const showMobileSearchIcon = !(isAnonymous && (isHome || sidebarVisible));
	// A guest on an inner page has search, DONATE and SIGN IN in row 1. A tighter
	// gap fits a 360px screen; below that DONATE waits for the open menu.
	const crowdedGuestRow = isAnonymous && showMobileSearchIcon;

	// Marker for the mobile --header-height override in tailwind.css so it
	// only applies on pages that actually mount this topbar.
	useEffect(() => {
		document.body.setAttribute('data-modern-topbar', '');
		return () => {
			document.body.removeAttribute('data-modern-topbar');
		};
	}, []);

	return (
		<>
			<header
				data-modern-track
				data-topbar
				className="fixed inset-x-0 z-60 w-full border-b-2 border-white/10 bg-bg-overlay text-text-on-chrome-strong"
			>
				<div className={cn('flex items-center px-4 h-15 sm:h-22.5 gap-2')}>
					<TopbarSidebarToggle />
					<TopbarLogo />
					<TopbarSearchDesktop />
					{showMobileSearchIcon ? (
						<TopbarIconButton
							onClick={openMobileSearch}
							aria-label="Open search"
							className="sm:hidden ml-auto"
						>
							<Icon name="magnifyingGlass" size={20} decorative />
						</TopbarIconButton>
					) : (
						<span aria-hidden="true" className="sm:hidden ml-auto" />
					)}
					<TopbarDonateButton iconOnlyBelowMd={!isAnonymous} className="hidden sm:inline-flex" />
					{/* On mobile, signed-in users get DONATE in row 2 beside UPLOAD MEDIA. */}
					{isAnonymous ? (
						<TopbarDonateButton
							showIcon={false}
							className={crowdedGuestRow ? 'max-[359px]:hidden sm:hidden' : 'sm:hidden'}
						/>
					) : null}
					<div className="hidden sm:inline-flex shrink-0">
						<TopbarUploadButton />
					</div>
					<TopbarNotificationButton />
					<TopbarUserMenu />
				</div>
				<TopbarMobileBar />
			</header>
			<TopbarSearchMobileOverlay />
		</>
	);
}
