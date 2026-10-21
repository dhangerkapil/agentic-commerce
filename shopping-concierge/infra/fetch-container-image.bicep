// Reads back the image a Container App is currently running, or nothing if it has never
// been created.
//
// ## Why this is a module and not four lines in `main.bicep`
//
// It was four lines in `main.bicep` first, and ARM refused the template outright:
//
//     InvalidTemplate: Deployment template validation failed: 'Circular dependency
//     detected on resource: .../Microsoft.App/containerApps/ac-shopping-api'.
//
// `main.bicep` declares that app. An `existing` alias for the same name is still the same
// resource, so reading it there makes the app's own definition depend on the app — and a
// resource cannot be an input to itself. The alias makes the code look like it is talking
// about a different thing; ARM resolves by resource id and is not fooled.
//
// A nested deployment breaks the cycle for real rather than cosmetically. The template
// below does not declare the app, so nothing here depends on it being created; the outer
// template depends on this deployment, and this deployment depends on nothing. The value
// crossing that boundary is the same value.
//
// ## Why an empty string rather than a default image
//
// The caller owns the fallback. This module reports what is deployed and says "nothing"
// when the answer is nothing, which keeps the bootstrap placeholder in one place instead
// of two that can disagree about what a first provision looks like.

@description('Name of the Container App to read. Not required to exist unless `exists` is true.')
param name string

@description('Whether that app has been created. False on a first provision, when there is no running image to preserve.')
param exists bool

resource existingApp 'Microsoft.App/containerApps@2024-03-01' existing = if (exists) {
  name: name
}

// BCP318 says this access may be null, and Bicep is right that it cannot prove otherwise:
// the compiler does not know the ternary and the resource condition are the same test.
// ARM does. A conditional expression compiles to `if()`, and only the branch it returns is
// evaluated — which is the documented way to reference a resource that exists under one
// condition and not the other:
// https://learn.microsoft.com/azure/azure-resource-manager/templates/template-functions-logical#if
//
// That guarantee carries one precondition: the condition has to be resolvable at the start
// of the deployment, so a `reference()` cannot appear in it. `exists` is a plain bool
// parameter, which is the cheapest way to satisfy that and the reason the flag is passed in
// rather than derived here from the registry or the app itself.
#disable-next-line BCP318
output image string = exists ? existingApp.properties.template.containers[0].image : ''
