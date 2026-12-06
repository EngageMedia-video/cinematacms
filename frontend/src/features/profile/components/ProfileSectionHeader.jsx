import { Icon, Text } from '../../shared/components';

export function ProfileSectionHeader({ icon, title, as = 'h3', id, action = null }) {
	return (
		<div className="flex items-center gap-2">
			<span className="inline-flex h-6 w-6 shrink-0 items-center justify-center overflow-hidden rounded-full bg-bg-emblem-blue text-text-on-emblem sm:h-8 sm:w-8">
				<Icon name={icon} size={32} decorative style={{ width: '100%', height: '100%' }} />
			</span>
			<div className="flex min-w-0 flex-1 items-center justify-between gap-4">
				<Text as={as} id={id} variant="h6-bold" className="m-0 text-text">
					{title}
				</Text>
				{action}
			</div>
		</div>
	);
}
