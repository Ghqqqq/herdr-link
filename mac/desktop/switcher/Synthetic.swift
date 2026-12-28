import Foundation
import SwitcherCore
actor DummyDesktop: DesktopControlling {
    var calls:[String]=[]
    func closeDesktop(){calls.append("closed-test")}
    func reopenDesktop(){calls.append("reopened-test")}
}
actor FailureOnVerify: CodexIdentityReading {
    var n=0
    func readIdentity(profileHome:URL) async throws->AccountIdentity {
        n+=1
        if n==2 { throw Refused.identityMismatch }
        return try await CredentialIdentity().readIdentity(profileHome:profileHome)
    }
}
@main struct Check {
    static func main() async throws {
        let root=URL(fileURLWithPath:FileManager.default.currentDirectoryPath).appendingPathComponent("build/check-"+UUID().uuidString)
        let support=root.appendingPathComponent("registry"), active=root.appendingPathComponent("local")
        try FileManager.default.createDirectory(at:active,withIntermediateDirectories:true)
        let agy=FileOnlyAntigravityCredentialStore(tokenFileURL:root.appendingPathComponent("fake-agy.json"))
        let store=AccountStore(baseURL:support,activeHomeURL:active,antigravityStore:agy)
        let desktop=DummyDesktop()
        var profiles:[AccountProfile]=[]
        for i in 0...1 {
            let profile=AccountProfile(id:UUID(),displayName:"Lab \(i)",email:nil,accountID:"lab-\(i)",createdAt:Date())
            let dir=try await store.createProfileDirectory(id:profile.id)
            let sample=try JSONSerialization.data(withJSONObject:["tokens":["account_id":"lab-\(i)"]])
            try sample.write(to:dir.appendingPathComponent("auth.json"))
            if i==0 {try sample.write(to:active.appendingPathComponent("auth.json"))}
            try await store.addProfile(profile)
            profiles.append(profile)
        }
        let a=profiles[0].id,b=profiles[1].id
        try await store.commitActiveAccountID(a)
        let registry=try Data(contentsOf:support.appendingPathComponent("accounts.json"))
        let index=try JSONDecoder().decode(ProfileIndex.self,from:registry)
        let forward=Selection(current:a,target:b)
        _=try index.validate(forward)
        let reverse=Selection(current:b,target:a)
        do { _=try index.validate(reverse); fatalError("allowed stale active profile") }
        catch Refused.changed {print("stale guard OK")}
        try await transfer(forward,store:store,desktop:desktop)
        let changed=try await store.loadRegistry()
        precondition(changed.activeAccountID==b)
        try await transfer(reverse,store:store,desktop:desktop)
        let same=try await store.loadRegistry()
        precondition(same.activeAccountID==a)
        let calls=await desktop.calls
        precondition(calls==["closed-test","reopened-test","closed-test","reopened-test"])
        print("A→B and B→A, identity and reopen OK")
        do {
            try await SwitchService(desktop:desktop,store:store,codex:FailureOnVerify()).switchAccount(to:b)
            fatalError("verification failure expected")
        } catch let e as OperationError {
            precondition(e.stage == .verifyTargetIdentity)
        }
        let original=try await CredentialIdentity().readIdentity(profileHome:active)
        precondition(original.matches(profiles[0]))
        let last=try await store.loadRegistry()
        precondition(last.activeAccountID==a)
        print("upstream restore after verification failure OK")
        let accountOne="first@example.invalid",accountTwo="second@example.invalid"
        func fakeAgy(_ name:String) throws ->Data {
            try JSONSerialization.data(withJSONObject:["token":["access_token":"unit-test-noncredential"],"id_token_email":name])
        }
        try agy.writeActiveCredential(fakeAgy(accountOne))
        let initialAG=try await store.syncActiveAntigravityCredential()
        let ag1=initialAG.activeAntigravityAccountID!
        let target=AccountProfile(id:UUID(),provider:.antigravity,displayName:"AG 2",email:accountTwo,accountID:accountTwo,createdAt:Date())
        let agDir=try await store.createProfileDirectory(id:target.id)
        try fakeAgy(accountTwo).write(to:agDir.appendingPathComponent(AntigravityCredential.tokenFileName))
        try await store.addProfile(target)
        let callsBefore=await desktop.calls
        let agIndex=try JSONDecoder().decode(ProfileIndex.self,from:Data(contentsOf:support.appendingPathComponent("accounts.json")))
        let change=Selection(current:ag1,target:target.id,provider:.antigravity)
        _=try agIndex.validate(change)
        let codexBytesBefore=try Data(contentsOf:active.appendingPathComponent("auth.json"))
        try await transfer(change,store:store,desktop:desktop)
        let now=try await store.loadRegistry()
        let activeAG=try await store.readActiveAntigravityIdentity()
        precondition(now.activeAntigravityAccountID==target.id && now.activeAccountID==a && activeAG.matches(target))
        try await transfer(Selection(current:target.id,target:ag1,provider:.antigravity),store:store,desktop:desktop)
        let restored=try await store.loadRegistry()
        let callsAfter=await desktop.calls
        let codexBytesAfter=try Data(contentsOf:active.appendingPathComponent("auth.json"))
        precondition(callsBefore==callsAfter && restored.activeAntigravityAccountID==ag1 && codexBytesBefore==codexBytesAfter)
        do { _=try agIndex.validate(Selection(current:ag1,target:a,provider:.antigravity));fatalError("provider mixup") }
        catch Refused.changed {print("cross-provider mismatch blocked")}
        print("Antigravity A→B→A OK, Codex and desktop untouched")
    }
}
