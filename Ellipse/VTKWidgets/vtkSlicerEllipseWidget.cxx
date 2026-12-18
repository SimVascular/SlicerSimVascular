/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#include "vtkSlicerEllipseWidget.h"

// Ellipse MRML includes
#include "vtkMRMLMarkupsEllipseNode.h"

// Ellipse VTKWidgets includes
#include "vtkSlicerEllipseRepresentation2D.h"
#include "vtkSlicerEllipseRepresentation3D.h"

// VTK includes
#include <vtkCamera.h>
#include <vtkMath.h>
#include <vtkMatrix4x4.h>
#include <vtkObjectFactory.h>
#include <vtkRenderer.h>

// MRML includes
#include <vtkMRMLInteractionEventData.h>
#include <vtkMRMLInteractionNode.h>
#include <vtkMRMLMarkupsDisplayNode.h>
#include <vtkMRMLSliceNode.h>

//------------------------------------------------------------------------------
vtkStandardNewMacro(vtkSlicerEllipseWidget);

//------------------------------------------------------------------------------
vtkSlicerEllipseWidget::vtkSlicerEllipseWidget() {}

//------------------------------------------------------------------------------
vtkSlicerEllipseWidget::~vtkSlicerEllipseWidget() = default;

//------------------------------------------------------------------------------
void vtkSlicerEllipseWidget::CreateDefaultRepresentation(vtkMRMLMarkupsDisplayNode* markupsDisplayNode, vtkMRMLAbstractViewNode* viewNode, vtkRenderer* renderer)
{
  vtkSmartPointer<vtkSlicerMarkupsWidgetRepresentation> rep = nullptr;
  if (vtkMRMLSliceNode::SafeDownCast(viewNode))
  {
    rep = vtkSmartPointer<vtkSlicerEllipseRepresentation2D>::New();
  }
  else
  {
    rep = vtkSmartPointer<vtkSlicerEllipseRepresentation3D>::New();
  }
  this->SetRenderer(renderer);
  this->SetRepresentation(rep);
  rep->SetViewNode(viewNode);
  rep->SetMarkupsDisplayNode(markupsDisplayNode);
  rep->UpdateFromMRML(nullptr, 0); // full update
}

//------------------------------------------------------------------------------
vtkSlicerMarkupsWidget* vtkSlicerEllipseWidget::CreateInstance() const
{
  vtkObject* ret = vtkObjectFactory::CreateInstance("vtkSlicerEllipseWidget");
  if (ret)
  {
    return static_cast<vtkSlicerEllipseWidget*>(ret);
  }

  vtkSlicerEllipseWidget* result = new vtkSlicerEllipseWidget;
#ifdef VTK_HAS_INITIALIZE_OBJECT_BASE
  result->InitializeObjectBase();
#endif
  return result;
}

//------------------------------------------------------------------------------
bool vtkSlicerEllipseWidget::PlacePoint(vtkMRMLInteractionEventData* eventData)
{
  bool success = this->Superclass::PlacePoint(eventData);
  if (!success)
  {
    return false;
  }

  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(this->GetMarkupsNode());
  if (!ellipseNode)
  {
    return true;
  }

  if (ellipseNode->GetNumberOfDefinedControlPoints(true) == 2)
  {
    // Center and the first axis point were just confirmed (2 real clicks, same
    // feel as Circle). Capture the view normal now - needed to compute the
    // perpendicular direction below - then auto-add the second axis point so the
    // node reaches its RequiredNumberOfControlPoints=3 without a 3rd click.
    this->CaptureNormalFromCurrentView(ellipseNode);
    this->AddPerpendicularSecondAxisPoint(ellipseNode);
    this->EndPlacementIfRequiredPointsReached(ellipseNode);
  }
  else if (ellipseNode->GetNumberOfDefinedControlPoints(true) == ellipseNode->GetRequiredNumberOfControlPoints())
  {
    this->CaptureNormalFromCurrentView(ellipseNode);
  }

  return true;
}

//------------------------------------------------------------------------------
bool vtkSlicerEllipseWidget::ProcessMouseMove(vtkMRMLInteractionEventData* eventData)
{
  bool processed = this->Superclass::ProcessMouseMove(eventData);

  vtkMRMLMarkupsEllipseNode* ellipseNode = vtkMRMLMarkupsEllipseNode::SafeDownCast(this->GetMarkupsNode());
  if (ellipseNode && this->WidgetState == WidgetStateDefine && this->PreviewPointIndex == 1)
  {
    // The first axis point is being live-previewed (not yet clicked to confirm):
    // keep the 3D orientation tracking the current view while the user drags,
    // rather than only snapping to it once PlacePoint() fires on the final click.
    this->CaptureNormalFromCurrentView(ellipseNode);
    processed = true;
  }

  return processed;
}

//------------------------------------------------------------------------------
void vtkSlicerEllipseWidget::CaptureNormalFromCurrentView(vtkMRMLMarkupsEllipseNode* ellipseNode)
{
  double normal_World[3] = { 0.0, 0.0, 1.0 };

  vtkMRMLSliceNode* sliceNode = this->WidgetRep ? vtkMRMLSliceNode::SafeDownCast(this->WidgetRep->GetViewNode()) : nullptr;
  if (sliceNode)
  {
    vtkMatrix4x4* sliceToRAS = sliceNode->GetSliceToRAS();
    normal_World[0] = sliceToRAS->GetElement(0, 2);
    normal_World[1] = sliceToRAS->GetElement(1, 2);
    normal_World[2] = sliceToRAS->GetElement(2, 2);
    vtkMath::Normalize(normal_World);
  }
  else if (this->Renderer && this->Renderer->GetActiveCamera())
  {
    this->Renderer->GetActiveCamera()->GetViewPlaneNormal(normal_World);
  }

  ellipseNode->SetNormalWorld(normal_World);
}

//------------------------------------------------------------------------------
void vtkSlicerEllipseWidget::AddPerpendicularSecondAxisPoint(vtkMRMLMarkupsEllipseNode* ellipseNode)
{
  double center[3] = { 0.0 };
  double p1[3] = { 0.0 };
  double normal[3] = { 0.0 };
  ellipseNode->GetNthControlPointPositionWorld(0, center);
  ellipseNode->GetNthControlPointPositionWorld(1, p1);
  ellipseNode->GetNormalWorld(normal);

  double axis1[3] = { 0.0 };
  vtkMath::Subtract(p1, center, axis1);
  double axis1Length = vtkMath::Norm(axis1);

  double perp[3] = { 0.0 };
  vtkMath::Cross(normal, axis1, perp);
  if (vtkMath::Normalize(perp) < 1e-6)
  {
    // Degenerate (zero-length first axis): fall back to an arbitrary in-plane direction.
    double arbitrary[3] = { 1.0, 0.0, 0.0 };
    vtkMath::Cross(normal, arbitrary, perp);
    if (vtkMath::Normalize(perp) < 1e-6)
    {
      arbitrary[0] = 0.0;
      arbitrary[1] = 1.0;
      arbitrary[2] = 0.0;
      vtkMath::Cross(normal, arbitrary, perp);
      vtkMath::Normalize(perp);
    }
  }

  double p2[3] = { center[0] + perp[0] * axis1Length, //
    center[1] + perp[1] * axis1Length, //
    center[2] + perp[2] * axis1Length };
  ellipseNode->AddControlPointWorld(p2);
}

//------------------------------------------------------------------------------
void vtkSlicerEllipseWidget::EndPlacementIfRequiredPointsReached(vtkMRMLMarkupsEllipseNode* ellipseNode)
{
  // Mirrors the tail of vtkSlicerMarkupsWidget::PlacePoint() (vtkSlicerMarkupsWidget.cxx),
  // which is what normally decides whether to exit place mode once a node's required
  // control points are all defined. That check never runs for our 3rd point since it's
  // added programmatically rather than through the base class's own PlacePoint().
  vtkMRMLInteractionNode* interactionNode = this->GetInteractionNode();
  if (!interactionNode)
  {
    return;
  }

  bool requiredPointsReached = ellipseNode->GetRequiredNumberOfControlPoints() > 0 && //
    ellipseNode->GetNumberOfControlPoints() >= ellipseNode->GetRequiredNumberOfControlPoints() && //
    ellipseNode->GetNumberOfUndefinedControlPoints() == 0;

  if (requiredPointsReached && !interactionNode->GetPlaceModePersistence())
  {
    interactionNode->SetCurrentInteractionMode(vtkMRMLInteractionNode::ViewTransform);
    if (this->GetMarkupsDisplayNode())
    {
      this->GetMarkupsDisplayNode()->SetActiveControlPoint(2);
    }
    this->WidgetState = WidgetStateOnWidget;
  }
}
