import PropTypes from 'prop-types';
import { useId } from 'react';
import { Button, Dialog, DialogClose, DialogContent, Icon } from '../../../shared/components';
import { cn } from '../../../shared/utils/classNames';
import rippleDecoration from './assets/impact-ripple.svg';
import { ImpactGroupHeading } from './ImpactGroup';

// The Figma "CI Expansion" dialog that VIEW ALL opens: every entry of one group. It grows up to
// 70% of the viewport height, then scrolls.
export function ImpactGroupDialog({
	children,
	count,
	iconKey,
	onOpenChange,
	open = false,
	title,
	variant = 'entries',
}) {
	const headingId = useId();

	return (
		<Dialog open={open} onOpenChange={onOpenChange}>
			<DialogContent
				aria-label={title}
				className="w-full max-w-[640px] overflow-hidden rounded-[16px] bg-linear-to-br from-bg-surface from-35% to-bg-page p-0 shadow-lg"
			>
				{/* Outside the scrolling list so the overhanging art cannot widen its scroll area. */}
				<img
					src={rippleDecoration}
					alt=""
					aria-hidden="true"
					width={298}
					height={295}
					className="pointer-events-none absolute right-[-130px] bottom-[-120px] h-[295px] w-[298px] invert dark:invert-0"
				/>
				<div className="relative flex max-h-[70vh] flex-col gap-8 overflow-y-auto p-6">
					<div className="flex items-center justify-between gap-4">
						<ImpactGroupHeading as="h2" id={headingId} count={count} iconKey={iconKey} title={title} />
						<DialogClose>
							<Button
								type="button"
								variant="icon"
								size="sm"
								aria-label="Close"
								// The orange of ADD IMPACT, and its hover shade.
								className="shrink-0 text-bg-secondary hover:text-bg-secondary-hover"
								icon={<Icon name="close" decorative />}
							/>
						</DialogClose>
					</div>
					<ul
						aria-labelledby={headingId}
						className={cn(
							'm-0 flex list-none flex-col p-0 sm:pl-[30px]',
							variant === 'playlists' ? 'gap-2' : 'gap-3'
						)}
					>
						{children}
					</ul>
				</div>
			</DialogContent>
		</Dialog>
	);
}

ImpactGroupDialog.propTypes = {
	children: PropTypes.node,
	count: PropTypes.number.isRequired,
	iconKey: PropTypes.string.isRequired,
	onOpenChange: PropTypes.func.isRequired,
	open: PropTypes.bool,
	title: PropTypes.string.isRequired,
	// Figma spaces playlist items 8px apart and impact cards 12px.
	variant: PropTypes.oneOf(['entries', 'playlists']),
};
