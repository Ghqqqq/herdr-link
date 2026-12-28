import Foundation
import SwitcherCore

enum Refused: Error { case changed, userDeclined, busy, identityMismatch }
struct Selection: Decodable, Sendable {
    let current: UUID
    let target: UUID
    let provider:AccountProvider?
    var service:AccountProvider {provider ?? .codex}
    init(current:UUID,target:UUID,provider:AccountProvider?=nil){
        self.current=current;self.target=target;self.provider=provider
    }
}
struct ProfileIndex: Decodable {
    struct Row: Decodable {
        let id: UUID
        let provider: String?
        let displayName: String
        let email: String?
        var localCaption: String {
            let s=String(displayName.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) }.prefix(56))
            let mail=email?.split(separator:"@").first.map { String($0.prefix(2))+"•••" } ?? ""
            return s.contains("@") ? mail+" · "+id.uuidString.prefix(4) : s+"  ("+id.uuidString.prefix(4)+")"
        }
    }
    let accounts:[Row]
    let activeAccountID:UUID?
    let activeAntigravityAccountID:UUID?
    func validate(_ choice:Selection) throws -> (Row,Row) {
        let selected=choice.service == .codex ? activeAccountID:activeAntigravityAccountID
        guard selected==choice.current, choice.target != choice.current,
              let a=accounts.first(where:{$0.id==choice.current && ($0.provider ?? "codex")==choice.service.rawValue}),
              let b=accounts.first(where:{$0.id==choice.target && ($0.provider ?? "codex")==choice.service.rawValue})
        else {throw Refused.changed}
        return (a,b)
    }
}

// Executed only after local confirmation. The upstream service is the sole login writer.
func transfer(_ change:Selection, store:AccountStore, desktop:any DesktopControlling) async throws {
    let reg=try await store.loadRegistry()
    guard reg.activeAccountID(for:change.service)==change.current,change.current != change.target,
          let a=reg.accounts.first(where:{$0.id==change.current && $0.provider == change.service}),
          let b=reg.accounts.first(where:{$0.id==change.target && $0.provider == change.service})
    else {throw Refused.changed}
    let reader=CredentialIdentity()
    if change.service == .codex {
        let original=try await reader.readIdentity(profileHome:store.activeCodexHome())
        let to=try await reader.readIdentity(profileHome:store.profileHome(id:change.target))
        guard original.matches(a),to.matches(b) else {throw Refused.identityMismatch}
    }
    // Antigravity verification is done inside SwitchService, with its own provider-specific store.
    let unaffected:AccountProvider = change.service == .codex ? .antigravity : .codex
    let service=SwitchService(desktop:desktop,store:store,codex:reader)
    try await service.switchAccount(to:change.target)
    let end=try await store.loadRegistry()
    guard end.activeAccountID(for:change.service)==change.target,
          end.activeAccountID(for:unaffected)==reg.activeAccountID(for:unaffected) else {throw Refused.changed}
}
