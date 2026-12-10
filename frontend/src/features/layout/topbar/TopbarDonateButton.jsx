import React from 'react';

import { Icon } from '../../shared/components/Icon';
import { Link } from '../../shared/components/Link/Link';
import { cn } from '../../shared/utils/classNames';

export const DONATE_URL = 'https://support.cinemata.org';

// The site donation link. Keep it separate from filmmaker donations (#272).
// rel omits noreferrer so the donation site still sees the Cinemata referrer.
// iconOnlyBelowMd keeps a crowded 640-767px row from overflowing; the label
// stays in the accessible name.
export function TopbarDonateButton({ className = '', showIcon = true, iconOnlyBelowMd = false }) {
	return (
		<Link
			variant="secondary"
			href={DONATE_URL}
			target="_blank"
			rel="noopener"
			title={iconOnlyBelowMd ? 'Donate' : undefined}
			data-analytics-action="donate_click"
			icon={showIcon ? <Icon name="donate" decorative /> : null}
			className={cn(
				'h-10 shrink-0 whitespace-nowrap py-0',
				iconOnlyBelowMd && 'max-md:gap-0 max-md:px-size-10',
				className
			)}
		>
			{iconOnlyBelowMd ? <span className="max-md:sr-only">DONATE</span> : 'DONATE'}
		</Link>
	);
}
