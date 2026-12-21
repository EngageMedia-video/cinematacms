import React from 'react';
import { format } from 'timeago.js';
import { useMarkAsRead } from '../hooks/useMarkAsRead';
import { getBadgeForType, isImpactNotification } from '../notificationBadge';
import { Icon } from '../../shared/components/Icon';
import { getImpactIconConfig } from '../../video-viewer/components/community-impact/impactIcons';
import cinemataEmblem from '../assets/cinemata-emblem.png';

const ITEM_THEMES = {
	dark: {
		readBg: 'bg-bg-surface',
		unreadBg: 'bg-bg-surface-highlight',
		hoverBg: 'hover:bg-bg-surface-muted',
		avatarBg: 'bg-bg-surface-muted',
		badgeBorder: 'border-bg-surface',
		messageText: 'text-text',
		metaText: 'text-text-muted',
		menuText: 'text-text-muted',
	},
	light: {
		readBg: 'bg-bg-surface',
		unreadBg: 'bg-bg-surface-highlight',
		hoverBg: 'hover:bg-bg-surface-muted',
		avatarBg: 'bg-bg-surface-muted',
		badgeBorder: 'border-bg-surface',
		messageText: 'text-text',
		metaText: 'text-text-muted',
		menuText: 'text-text-muted',
	},
};

function escapeRegExp(text) {
	return text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

// Community impact cards name the names to bold in metadata.emphasis.
function renderEmphasis(message, emphasis) {
	const pattern = new RegExp(`(${emphasis.map(escapeRegExp).join('|')})`, 'g');
	return message.split(pattern).map((part, index) =>
		emphasis.includes(part) ? (
			<span key={index} className="font-bold">
				{part}
			</span>
		) : (
			part
		)
	);
}

function renderMessage(notification) {
	const emphasis = (notification.metadata?.emphasis ?? []).filter(Boolean);
	if (emphasis.length) {
		return renderEmphasis(notification.message, emphasis);
	}

	const actorName = notification.actor?.username;
	if (actorName && notification.message.startsWith(actorName)) {
		const rest = notification.message.slice(actorName.length);
		return (
			<>
				<span className="font-bold">{actorName}</span>
				{rest}
			</>
		);
	}
	return notification.message;
}

function ActorAvatar({ actor, avatarBg }) {
	return (
		<span className={`block h-[32px] w-[32px] overflow-hidden rounded-full ${avatarBg}`}>
			{actor?.thumbnail_url ? (
				<img src={actor.thumbnail_url} alt="" className="h-full w-full object-cover" />
			) : (
				<span className="flex h-full w-full items-center justify-center bg-bg-skeleton-strong text-[14px] font-semibold leading-none text-text">
					{(actor?.username ?? '?').slice(0, 2).toUpperCase()}
				</span>
			)}
		</span>
	);
}

// Moderation results come from Cinemata, so they show its emblem instead of a person.
function CinemataAvatar() {
	return (
		<span className="relative block h-[32px] w-[32px] rounded-full bg-cinemata-pacific-deep-50">
			<img
				src={cinemataEmblem}
				alt=""
				data-testid="cinemata-avatar"
				className="absolute left-[5px] top-[5px] h-[22px] w-[20px] object-cover"
			/>
		</span>
	);
}

// The sender's avatar with a small badge for the impact's category in its corner.
function ImpactAvatar({ notification, avatarBg }) {
	const category = getImpactIconConfig(notification.metadata?.impact_category);
	const fromCinemata = notification.metadata?.sender === 'cinemata' || !notification.actor;

	return (
		<div className="relative size-[36px] shrink-0">
			<span className="absolute left-[2px] top-[2px]">
				{fromCinemata ? <CinemataAvatar /> : <ActorAvatar actor={notification.actor} avatarBg={avatarBg} />}
			</span>
			<span
				aria-hidden="true"
				data-testid="impact-category-badge"
				className={`absolute left-[18px] top-[18px] flex size-[18px] items-center justify-center rounded-full ${category.iconShellClassName}`}
			>
				<Icon name={category.iconName} size={12} decorative />
			</span>
		</div>
	);
}

export function NotificationItem({ notification, theme = 'dark' }) {
	const { mutateAsync: markAsRead } = useMarkAsRead();
	const isImpact = isImpactNotification(notification.notification_type);
	const badge = getBadgeForType(notification.notification_type);
	const itemTheme = ITEM_THEMES[theme] ?? ITEM_THEMES.dark;

	async function handleClick() {
		const url = notification.action_url;
		if (!notification.is_read) {
			await markAsRead(notification.id).catch((err) => {
				console.error(`markAsRead failed for notification ${notification.id}`, err);
			});
		}
		if (url && url.startsWith('/') && !url.startsWith('//')) {
			window.CinemataAnalytics?.track('notification_click');
			window.CinemataAnalytics?.markNavigationIntent();
			window.location.href = url;
		}
	}

	const rowBg = notification.is_read ? itemTheme.readBg : itemTheme.unreadBg;

	return (
		<div
			role="button"
			tabIndex={0}
			onClick={handleClick}
			onKeyDown={(e) => {
				if (e.key === 'Enter' || e.key === ' ') {
					e.preventDefault();
					handleClick();
				}
			}}
			className={`relative flex min-h-[108px] cursor-pointer items-start gap-[16px] px-[22px] py-[16px] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring-focus ${rowBg} ${itemTheme.hoverBg}`}
		>
			{isImpact ? (
				<ImpactAvatar notification={notification} avatarBg={itemTheme.avatarBg} />
			) : (
				<div className="relative shrink-0">
					<ActorAvatar actor={notification.actor} avatarBg={itemTheme.avatarBg} />
					{badge ? (
						<span
							aria-hidden="true"
							className={`absolute left-[8px] top-[20px] flex h-[32px] w-[32px] items-center justify-center rounded-full border-[3px] ${itemTheme.badgeBorder} ${badge.bgClass}`}
						>
							<Icon name={badge.icon} size={18} decorative />
						</span>
					) : null}
				</div>
			)}
			<div className="flex min-w-0 flex-1 flex-col gap-[8px]">
				<p className={`m-0 max-w-[325px] text-[16px] leading-[24px] tracking-normal ${itemTheme.messageText}`}>
					{renderMessage(notification)}
				</p>
				<p className={`m-0 text-[14px] leading-[20px] tracking-normal ${itemTheme.metaText}`}>
					{format(notification.created_at)}
				</p>
			</div>
			<i
				className={`material-icons shrink-0 ${itemTheme.menuText}`}
				aria-hidden="true"
				style={{ fontSize: '22px' }}
			>
				more_vert
			</i>
		</div>
	);
}
