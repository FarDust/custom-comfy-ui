declare module '@comfy/extension-host' {
  interface SidebarTab {
    id: string
    title: string
    icon: string
    tooltip: string
    type: 'custom'
    render(container: HTMLElement): void
    destroy(): void
  }

  export const app: {
    registerExtension(extension: { name: string; setup(): void }): void
    extensionManager: {
      registerSidebarTab(tab: SidebarTab): void
    }
  }
}
